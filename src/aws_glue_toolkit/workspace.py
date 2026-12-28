"""Ephemeral pip workspaces, host ``pip.conf`` snapshots, and dep staging.

Single owner of temporary staging directories, lazily loaded private
``pip._internal`` configuration reading, ``files/`` archive copies, and
``deps.tar`` bundling for local directory ``file:`` dependencies.
"""

from __future__ import annotations

from configparser import ConfigParser
from contextlib import contextmanager
from dataclasses import dataclass
from errno import ELOOP, ENOENT, ENOTDIR
from io import StringIO
from os import scandir
from pathlib import Path
from shutil import Error as ShutilError, copyfile, copytree
from stat import S_ISDIR, S_IWUSR
from tarfile import open as tarfile_open
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from aws_glue_toolkit.dependencies import (
    PipError,
    RequirementPreparationError,
    resolve_file_dependency,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence
    from tarfile import TarInfo

    from aws_glue_toolkit.dependencies import FileDependency

__all__ = [
    "DEPS_TAR_NAME",
    "PIP_CONF_NAME",
    "StagedWorkspace",
    "container_pip_workspace",
    "container_temp_dir",
    "pip_workspace",
]

DEPS_TAR_NAME = "deps.tar"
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


# --- Data ---


@dataclass(frozen=True, slots=True)
class StagedWorkspace:
    """Staged temporary directory prepared for a container pip invocation.

    Attributes:
        path: Host path to the temporary workspace directory.
        has_deps_tar: ``True`` when ``deps.tar`` was written for directory
            ``file:`` dependencies and must be extracted inside the container.

    """

    path: Path
    has_deps_tar: bool


@dataclass(frozen=True, slots=True)
class _MountPrefixes:
    """Container URL prefixes used when rewriting ``file:`` dependencies.

    Attributes:
        work_mount: Container mount path for the staged workspace directory.
        staged_src_prefix: Container directory where ``deps.tar`` extracts.

    """

    work_mount: str
    staged_src_prefix: str


# --- Host pip configuration snapshot ---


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
    return {
        key: value
        for variant in OVERRIDE_ORDER
        for bucket in configuration.get_values_in_config(variant).values()
        for key, value in bucket.items()
    }


def _resolve_cert_path(option: str, raw_value: str) -> Path:
    """Validate and resolve a host ``cert`` or ``client-cert`` path."""
    try:
        path = Path(raw_value).expanduser().resolve()
        is_valid = (
            path.is_file()
            if option == "client-cert"
            else path.is_file() or path.is_dir()
        )
    except OSError as err:
        msg = f"pip {option} path is unreadable ({raw_value}): {err}"
        raise PipError(msg) from err
    if not is_valid:
        kind = "file" if option == "client-cert" else "path"
        msg = f"pip {option} {kind} not found: {raw_value}"
        raise PipError(msg)
    return path


def _rewrite_one_cert(
    option: str,
    raw_value: str,
    staged: dict[tuple[str, Path], str],
    *,
    work_mount: str,
) -> str:
    """Resolve one cert setting, register its copy, return container path."""
    host_path = _resolve_cert_path(option, raw_value)
    rel = staged.get((option, host_path))
    if rel is None:
        idx = sum(1 for opt, _ in staged if opt == option)
        rel = f"certs/{option}/{idx}/{host_path.name}"
        staged[(option, host_path)] = rel
    return f"{work_mount}/{rel}"


def _collect_pip_sections() -> dict[str, dict[str, str]]:
    """Collect winning host pip settings merged in pip override order."""
    sections: dict[str, dict[str, str]] = {}
    for key, value in _load_host_pip_settings().items():
        normalized = key.replace(":env:.", "global.", 1)
        section, _, option = normalized.partition(".")
        if not option or option in _PIP_CONFIG_SKIP_KEYS:
            continue
        sections.setdefault(section, {})[option] = str(value)
    return sections


def _rewrite_cert_settings(
    sections: dict[str, dict[str, str]],
    *,
    work_mount: str,
) -> list[tuple[Path, str]]:
    """Validate and rewrite ``cert`` / ``client-cert`` entries in place."""
    staged: dict[tuple[str, Path], str] = {}
    for options in sections.values():
        for option in _PIP_CERT_KEYS:
            raw_value = options.get(option)
            if raw_value is None:
                continue
            stripped = raw_value.strip()
            if not stripped:
                del options[option]
                continue
            options[option] = _rewrite_one_cert(
                option,
                stripped,
                staged,
                work_mount=work_mount,
            )
    return [(host_path, rel) for (_, host_path), rel in staged.items()]


def _prepare_pip_config(
    *,
    work_mount: str,
) -> tuple[str, list[tuple[Path, str]]]:
    """Build filtered container ``pip.conf`` INI and staged cert copies.

    Args:
        work_mount: Container mount path for the staged workspace directory.

    Returns:
        Tuple of ``(pip_conf_ini, cert_copies)`` where each copy entry is
        ``(resolved_host_path, relative_dest_under_work)``.

    Raises:
        PipError: Host pip configuration could not be loaded or parsed, or a
            configured ``cert``/``client-cert`` path is missing or invalid.

    """
    sections = _collect_pip_sections()
    cert_copies = _rewrite_cert_settings(sections, work_mount=work_mount)
    non_empty = {sec: opts for sec, opts in sections.items() if opts}
    if not non_empty:
        return "", []
    parser = ConfigParser(interpolation=None)
    parser.read_dict(non_empty)
    buffer = StringIO()
    parser.write(buffer, space_around_delimiters=True)
    return buffer.getvalue(), cert_copies


def _ensure_dirs_writable(root: Path) -> None:
    """Add ``u+w`` to copied directories so temp cleanup succeeds."""
    root.chmod(root.stat().st_mode | S_IWUSR)
    for child in root.rglob("*"):
        if child.is_dir() and not child.is_symlink():
            child.chmod(child.stat().st_mode | S_IWUSR)


def _copy_pip_certs(
    work: Path,
    cert_copies: Sequence[tuple[Path, str]],
) -> None:
    """Copy staged ``cert`` and ``client-cert`` entries into ``work``."""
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


# --- Local file: dependency staging ---


def _symlink_error_reason(err: OSError) -> str:
    """Classify a failed symlink ``stat()`` errno for diagnostics."""
    if err.errno == ELOOP:
        return "symlink cycle in dependency directory"
    if err.errno in {ENOENT, ENOTDIR}:
        return "broken symlink in dependency directory"
    return "unreadable symlink target in dependency directory"


def _stat_for_archive(
    path: Path,
    *,
    is_link: bool,
) -> tuple[int, tuple[int, int]]:
    """Follow symlinks with ``stat()``, raising clear errors on bad links."""
    try:
        info = path.stat()
    except OSError as err:
        if not is_link:
            raise
        try:
            target = str(path.readlink())
        except OSError:
            target = "<unreadable>"
        msg = f"{_symlink_error_reason(err)}: {path} -> {target}"
        raise RequirementPreparationError(msg) from err
    return info.st_mode, (info.st_dev, info.st_ino)


def _walk_dir_symlinks(
    directory: Path,
    ancestors: frozenset[tuple[int, int]],
) -> None:
    """Recursively reject broken symlinks and directory symlink cycles."""
    for entry in scandir(directory):
        path = Path(entry.path)
        mode, node_id = _stat_for_archive(path, is_link=entry.is_symlink())
        if not S_ISDIR(mode):
            continue
        if node_id in ancestors:
            target = str(path.readlink() if entry.is_symlink() else path)
            msg = f"symlink cycle in dependency directory: {path} -> {target}"
            raise RequirementPreparationError(msg)
        _walk_dir_symlinks(path, ancestors | {node_id})


def _validate_dir_symlinks(root: Path) -> None:
    """Ensure a local ``file:`` directory has no broken or cyclic symlinks.

    Args:
        root: Resolved host path to a local ``file:`` dependency directory.

    Raises:
        RequirementPreparationError: A broken, unreadable, or cyclic symlink
            was found.

    """
    info = root.stat()
    _walk_dir_symlinks(root, frozenset({(info.st_dev, info.st_ino)}))


def _tar_filter(info: TarInfo) -> TarInfo | None:
    """Mark regular files and dirs ``u+w`` and skip special entries.

    Args:
        info: Candidate archive member created by ``TarFile.gettarinfo``.

    Returns:
        Modified :class:`tarfile.TarInfo` for regular files, directories, and
        hard links, or ``None`` to skip special entries (such as FIFOs,
        sockets, and device nodes).

    """
    if info.isdir() or info.isreg():
        info.mode |= S_IWUSR
        return info
    if info.islnk():
        return info
    return None


def _assign_indices(
    deps: Sequence[FileDependency],
    *,
    is_dir: bool,
) -> dict[Path, int]:
    """Assign deterministic zero-based indices for unique dir or file deps.

    Args:
        deps: Resolved ``file:`` dependencies.
        is_dir: Select directory dependencies when ``True``, files otherwise.

    Returns:
        Mapping from unique resolved host path to zero-based index.

    """
    paths = sorted(
        {dep.host_path for dep in deps if dep.host_path.is_dir() is is_dir},
        key=str,
    )
    return {path: idx for idx, path in enumerate(paths)}


def _rewrite_one(
    spec: str,
    dep: FileDependency | None,
    dir_index: Mapping[Path, int],
    file_index: Mapping[Path, int],
    prefixes: _MountPrefixes,
) -> str:
    """Rewrite one non-blank spec to its staged container ``file://`` URL.

    Args:
        spec: Raw PEP 508 dependency string.
        dep: Resolved :class:`FileDependency`, or ``None`` for non-``file:``.
        dir_index: Assigned indices for unique directory dependencies.
        file_index: Assigned indices for unique file dependencies.
        prefixes: Container mount prefixes for staged files and directories.

    Returns:
        Dependency string rewritten for container ``pip``.

    """
    if dep is None:
        return spec.strip()
    if dep.host_path.is_dir():
        url = f"file://{prefixes.staged_src_prefix}/{dir_index[dep.host_path]}"
    else:
        idx = file_index[dep.host_path]
        url = f"file://{prefixes.work_mount}/files/{idx}/{dep.host_path.name}"
    return dep.replace_url(url)


def _rewrite_deps(
    specs: Sequence[str],
    project_dir: Path,
    prefixes: _MountPrefixes,
) -> tuple[tuple[str, ...], dict[Path, int], dict[Path, int]]:
    """Validate specs and assign staged indices for ``file:`` dependencies.

    Args:
        specs: Raw PEP 508 dependency strings.
        project_dir: Job root directory for resolving relative ``file:`` URLs.
        prefixes: Container mount prefixes for staged files and directories.

    Returns:
        Tuple of ``(rewritten_specs, dir_index, file_index)``.

    Raises:
        RequirementPreparationError: Any dependency spec could not be prepared.

    """
    resolved_project = project_dir.resolve()
    parsed = [
        resolve_file_dependency(spec, resolved_project) for spec in specs
    ]
    file_deps = [dep for dep in parsed if dep is not None]
    dir_index = _assign_indices(file_deps, is_dir=True)
    file_index = _assign_indices(file_deps, is_dir=False)
    rewritten = tuple(
        _rewrite_one(spec, dep, dir_index, file_index, prefixes)
        for spec, dep in zip(specs, parsed, strict=True)
        if dep is not None or spec.strip()
    )
    return rewritten, dir_index, file_index


# --- Public context managers ---


def _prepare_temp_target(
    root: Path,
    *,
    container_writable: bool,
    subdir: str | None,
) -> Path:
    """Create the yielded directory inside a private ``0o700`` ``root``."""
    root.chmod(0o700)
    if not container_writable:
        target = root if subdir is None else root / subdir
        target.mkdir(exist_ok=True)
        return target
    parent = root if subdir is None else root / "staging"
    if subdir is not None:
        parent.mkdir()
        parent.chmod(0o755)
    target = parent / ("work" if subdir is None else subdir)
    target.mkdir()
    target.chmod(0o777)
    return target


@contextmanager
def container_temp_dir(
    *,
    container_writable: bool = False,
    subdir: str | None = None,
) -> Generator[Path, None, None]:
    """Create a temporary directory and optional writable subdirectory.

    Keeps the outer temporary root private (``0o700``) so other local host
    users cannot traverse staged files. When ``container_writable`` is
    ``True``, yields an inner bind-mountable directory inside that private
    root: ``root / "work"`` (``0o777``) when ``subdir`` is ``None``, or
    ``root / "staging" / subdir`` with ``staging`` at ``0o755`` and
    ``subdir`` at ``0o777``.

    Args:
        container_writable: Relax inner directory permissions for container
            access while keeping the outer temp root at ``0o700``.
        subdir: Optional subdirectory name created inside the staging dir.

    Yields:
        Path to the temporary root (or ``root / subdir``) for host-only use,
        or the inner container-mountable directory when ``container_writable``
        is ``True``.

    """
    with TemporaryDirectory() as tmp:
        yield _prepare_temp_target(
            Path(tmp),
            container_writable=container_writable,
            subdir=subdir,
        )


@contextmanager
def pip_workspace(
    requirement_specs: Sequence[str],
    constraint_pins: Mapping[str, str],
    *,
    container_writable: bool = False,
) -> Generator[Path, None, None]:
    """Stage ``requirements.in`` and ``constraints.txt`` in a temp directory.

    Args:
        requirement_specs: Rewritten PEP 508 specs written to
            ``requirements.in``.
        constraint_pins: Package version constraints written to
            ``constraints.txt``.
        container_writable: Relax permissions for non-root container access.

    Yields:
        Host path to the staged workspace directory.

    """
    with container_temp_dir(container_writable=container_writable) as work:
        _ = (work / "requirements.in").write_text(
            "\n".join(requirement_specs),
            encoding="utf-8",
        )
        _ = (work / "constraints.txt").write_text(
            "\n".join(
                f"{name}=={version}"
                for name, version in constraint_pins.items()
            ),
            encoding="utf-8",
        )
        yield work


@contextmanager
def container_pip_workspace(
    specs: Sequence[str],
    project_dir: Path,
    constraint_pins: Mapping[str, str],
    *,
    work_mount: str,
    staged_src_prefix: str,
) -> Generator[StagedWorkspace, None, None]:
    """Stage a self-contained workspace bundle for container ``pip``.

    Writes ``requirements.in``, ``constraints.txt``, ``pip.conf``, local
    archive copies under ``files/``, and ``deps.tar`` for directory
    dependencies.

    Args:
        specs: Raw PEP 508 dependency strings for the job.
        project_dir: Job root directory for resolving relative ``file:`` URLs.
        constraint_pins: Package version constraints written to
            ``constraints.txt``.
        work_mount: Container mount path for the staged workspace directory.
        staged_src_prefix: Container directory where ``deps.tar`` extracts.

    Yields:
        :class:`StagedWorkspace` describing the staged host directory.

    Raises:
        PipError: Host pip configuration could not be loaded or parsed.
        RequirementPreparationError: Any dependency spec could not be prepared.

    """
    pip_config_ini, cert_copies = _prepare_pip_config(work_mount=work_mount)
    rewritten, dir_index, file_index = _rewrite_deps(
        specs,
        project_dir,
        _MountPrefixes(
            work_mount=work_mount,
            staged_src_prefix=staged_src_prefix,
        ),
    )
    with pip_workspace(
        rewritten,
        constraint_pins,
        container_writable=True,
    ) as work:
        _ = (work / PIP_CONF_NAME).write_text(pip_config_ini, encoding="utf-8")
        _copy_pip_certs(work, cert_copies)
        for path, idx in file_index.items():
            dest = work / "files" / str(idx)
            dest.mkdir(parents=True)
            _ = copyfile(path, dest / path.name)
        if dir_index:
            for path in dir_index:
                _validate_dir_symlinks(path)
            with tarfile_open(
                work / DEPS_TAR_NAME,
                "w",
                dereference=True,
            ) as archive:
                for path, idx in dir_index.items():
                    archive.add(path, arcname=str(idx), filter=_tar_filter)
        yield StagedWorkspace(path=work, has_deps_tar=bool(dir_index))
