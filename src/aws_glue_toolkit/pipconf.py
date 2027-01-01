"""Host ``pip.conf`` snapshotting and certificate staging for containers.

Sole owner of lazily loaded private ``pip._internal`` configuration reading.
Filters host-local keys and rewrites ``cert`` / ``client-cert`` paths purely
before copying certificates into a staged workspace.
"""

from __future__ import annotations

from configparser import ConfigParser
from io import StringIO
from pathlib import Path
from shutil import Error as ShutilError, copyfile, copytree
from stat import S_IWUSR
from typing import TYPE_CHECKING, cast

from aws_glue_toolkit.dependencies import PipError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "PIP_CONF_NAME",
    "copy_pip_certs",
    "prepare_pip_config",
]

PIP_CONF_NAME = "pip.conf"

# Host-local / path-bound options omitted from the container pip.conf.
_PIP_CONFIG_SKIP_KEYS = frozenset(
    {
        "cache-dir",
        "config-file",
        "log",
        "prefix",
        "python",
        "root",
        "src",
        "target",
    },
)

# Certificate options copied into work/certs/ and rewritten in pip.conf.
_PIP_CERT_KEYS = ("cert", "client-cert")


# --- Host pip configuration loading ---


def _load_host_pip_settings() -> dict[str, object]:
    """Load flat host pip settings merged in pip override order.

    Returns:
        Flat mapping of ``section.option`` keys to configured values.

    Raises:
        PipError: Host pip configuration could not be loaded or parsed.

    """
    from pip._internal.configuration import (  # noqa: PLC0415
        OVERRIDE_ORDER,
        Configuration,
    )
    from pip._internal.exceptions import (  # noqa: PLC0415
        ConfigurationError,
        ConfigurationFileCouldNotBeLoaded,
    )

    configuration = Configuration(isolated=False)
    try:
        configuration.load()
    except (ConfigurationFileCouldNotBeLoaded, ConfigurationError) as err:
        raise PipError(str(err)) from err
    settings: dict[str, object] = {}
    for variant in OVERRIDE_ORDER:
        values = configuration.get_values_in_config(variant)
        for key, value in values.items():
            # Older pip (e.g. 22.2) stores flat {option: value}; newer pip
            # nests values by config source.
            if isinstance(value, dict):
                settings.update(cast("dict[str, object]", value))
            else:
                settings[key] = value
    return settings


def _filter_pip_sections() -> dict[str, dict[str, str]]:
    """Collect host pip settings with host-local keys removed.

    Normalizes ``:env:.`` keys into the ``global`` section to match
    ``pip.conf`` INI layout.
    """
    sections: dict[str, dict[str, str]] = {}
    for key, value in _load_host_pip_settings().items():
        normalized = key.replace(":env:.", "global.", 1)
        section, _, option = normalized.partition(".")
        if not option or option in _PIP_CONFIG_SKIP_KEYS:
            continue
        sections.setdefault(section, {})[option] = str(value)
    return sections


# --- Certificate resolution, rewriting & filesystem helpers ---


def _resolve_cert_path(option: str, raw_value: str) -> Path:
    """Validate and resolve a host ``cert`` or ``client-cert`` path.

    Requires a regular file for ``client-cert`` and a regular file or
    directory for ``cert`` (rejecting special files such as FIFOs).
    """
    is_client = option == "client-cert"
    try:
        path = Path(raw_value).expanduser().resolve()
        is_valid = (
            path.is_file() if is_client else path.is_file() or path.is_dir()
        )
    except OSError as err:
        msg = f"pip {option} path is unreadable ({raw_value}): {err}"
        raise PipError(msg) from err
    if not is_valid:
        kind = "file" if is_client else "path"
        msg = f"pip {option} {kind} not found: {raw_value}"
        raise PipError(msg)
    return path


def _stage_one_cert(
    option: str,
    raw_value: str,
    staged: Mapping[tuple[str, Path], str],
    *,
    work_mount: str,
) -> tuple[str, dict[tuple[str, Path], str]]:
    """Resolve one cert setting without mutating ``staged``."""
    host_path = _resolve_cert_path(option, raw_value)
    key = (option, host_path)
    rel = staged.get(key)
    next_staged = dict(staged)
    if rel is None:
        idx = sum(1 for opt, _ in staged if opt == option)
        rel = f"certs/{option}/{idx}/{host_path.name}"
        next_staged[key] = rel
    return f"{work_mount}/{rel}", next_staged


def _rewrite_section_certs(
    options: Mapping[str, str],
    staged: Mapping[tuple[str, Path], str],
    *,
    work_mount: str,
) -> tuple[dict[str, str], dict[tuple[str, Path], str]]:
    """Return updated options and staged cert map for one INI section."""
    rewritten: dict[str, str] = {}
    current_staged = dict(staged)
    for option, raw_value in options.items():
        if option not in _PIP_CERT_KEYS:
            rewritten[option] = raw_value
            continue
        stripped = raw_value.strip()
        if not stripped:
            continue
        container_path, current_staged = _stage_one_cert(
            option,
            stripped,
            current_staged,
            work_mount=work_mount,
        )
        rewritten[option] = container_path
    return rewritten, current_staged


def _rewrite_cert_settings(
    sections: Mapping[str, Mapping[str, str]],
    *,
    work_mount: str,
) -> tuple[dict[str, dict[str, str]], list[tuple[Path, str]]]:
    """Return rewritten INI sections and cert copy entries purely."""
    rewritten_sections: dict[str, dict[str, str]] = {}
    staged: dict[tuple[str, Path], str] = {}
    for section, options in sections.items():
        rewritten, staged = _rewrite_section_certs(
            options,
            staged,
            work_mount=work_mount,
        )
        rewritten_sections[section] = rewritten
    cert_copies = [(host_path, rel) for (_, host_path), rel in staged.items()]
    return rewritten_sections, cert_copies


def _ensure_dirs_writable(root: Path) -> None:
    """Add ``u+w`` to copied directories so temp cleanup succeeds."""
    root.chmod(root.stat().st_mode | S_IWUSR)
    for child in root.rglob("*"):
        if child.is_dir() and not child.is_symlink():
            child.chmod(child.stat().st_mode | S_IWUSR)


# --- Public API ---


def prepare_pip_config(
    *,
    work_mount: str,
) -> tuple[str, list[tuple[Path, str]]]:
    """Build filtered container ``pip.conf`` INI and staged cert copies.

    Args:
        work_mount: Container mount path for the staged workspace directory.

    Returns:
        Tuple of ``(pip_conf_ini, cert_copies)`` where each copy entry is
        ``(resolved_host_path, relative_dest_under_work)``. Returns
        ``("", [])`` when no settings remain after filtering.

    Raises:
        PipError: Host pip configuration could not be loaded or parsed, or a
            configured ``cert``/``client-cert`` path is missing or invalid.

    """
    sections = _filter_pip_sections()
    rewritten, cert_copies = _rewrite_cert_settings(
        sections,
        work_mount=work_mount,
    )
    non_empty = {sec: opts for sec, opts in rewritten.items() if opts}
    if not non_empty:
        return "", []
    parser = ConfigParser(interpolation=None)
    parser.read_dict(non_empty)
    buffer = StringIO()
    parser.write(buffer, space_around_delimiters=True)
    return buffer.getvalue(), cert_copies


def copy_pip_certs(
    work: Path,
    cert_copies: Sequence[tuple[Path, str]],
) -> None:
    """Copy staged ``cert`` and ``client-cert`` entries into ``work``.

    Ensures copied directories are owner-writable (``u+w``) so temporary
    directory cleanup succeeds.

    Args:
        work: Staged host workspace directory.
        cert_copies: ``(resolved_host_path, relative_dest_under_work)`` pairs
            produced by :func:`prepare_pip_config`.

    Raises:
        PipError: Copying a certificate file or directory failed.

    """
    for host_path, rel in cert_copies:
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if host_path.is_dir():
                _ = copytree(host_path, dest)
                _ensure_dirs_writable(dest)
            else:
                _ = copyfile(host_path, dest)
        except (OSError, ShutilError) as err:
            msg = f"failed to copy pip cert path {host_path}: {err}"
            raise PipError(msg) from err
