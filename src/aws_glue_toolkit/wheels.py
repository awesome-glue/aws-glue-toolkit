"""Pure wheel policy, tag checks, metadata inspection, and pin partitioning.

Validates wheel-only staging directories, joint PEP 425 tags,
``Requires-Python``, and Glue pins without subprocesses or disk writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from re import compile as re_compile
from typing import TYPE_CHECKING, Final
from zipfile import BadZipFile, ZipFile

from packaging.metadata import parse_email
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import Version

from aws_glue_toolkit.config import WHEEL_ARCH
from aws_glue_toolkit.dependencies import PipError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from packaging.tags import Tag

    from aws_glue_toolkit.config import GlueRuntimeMetadata, WorkerArch

__all__ = [
    "ResolvedPackage",
    "check_resolved_requires_python",
    "compatible_pip_platforms",
    "missing_wheel_pins",
    "partition_pinned_wheels",
    "validate_wheels",
]

_MANYLINUX_PER_GLIBC_RE = re_compile(r"^manylinux_(\d+)_(\d+)_(.+)$")
_MIN_MANYLINUX_2014: tuple[int, int] = (2, 17)
_MIN_MANYLINUX_2010: tuple[int, int] = (2, 12)
_MIN_MANYLINUX_1: tuple[int, int] = (2, 5)
_METADATA_PATH_PARTS: Final[int] = 2


# --- Data ---


@dataclass(frozen=True, slots=True)
class ResolvedPackage:
    """One package version resolved by ``pip install --dry-run --report``."""

    name: str
    version: str
    requires_python: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _WheelPolicy:
    """Target platform, glibc, and Python tag policy for wheel checks."""

    target_arch: WorkerArch
    max_glibc: tuple[int, int]
    target_python: str
    allowed_py_abis: frozenset[tuple[str, str]]
    container_mode: bool


# --- Policy & tag helpers ---


def _parse_glibc(glibc: str) -> tuple[int, int]:
    """Parse a bundled ``major.minor`` glibc string into an integer pair."""
    major, minor = glibc.split(".")
    return int(major), int(minor)


def _format_glibc(max_glibc: tuple[int, int]) -> str:
    """Format a ``(major, minor)`` glibc pair as ``major.minor``."""
    return f"{max_glibc[0]}.{max_glibc[1]}"


def _allowed_python_abis(
    python_minor: tuple[int, int],
) -> frozenset[tuple[str, str]]:
    """Return allowed ``(interpreter, abi)`` tag pairs for Glue Python.

    Uses explicit CPython ABIs so host variants (``t``, ``d``) never leak in.
    """
    major, minor = python_minor
    interpreter = f"cp{major}{minor}"
    abis = (interpreter, "abi3", "none")
    return frozenset(
        (tag.interpreter, tag.abi)
        for tag in (
            *cpython_tags(
                python_version=python_minor,
                abis=abis,
                platforms=("any",),
            ),
            *compatible_tags(
                python_version=python_minor,
                interpreter=interpreter,
                platforms=("any",),
            ),
        )
    )


def _build_wheel_policy(
    runtime: GlueRuntimeMetadata,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> _WheelPolicy:
    """Build target wheel validation policy from Glue runtime metadata."""
    engines = runtime.core_engines
    return _WheelPolicy(
        target_arch=target_arch,
        max_glibc=_parse_glibc(runtime.glibc),
        target_python=engines.python,
        allowed_py_abis=_allowed_python_abis(engines.python_minor),
        container_mode=container_mode,
    )


def _python_remediation(
    target_python: str,
    *,
    container_mode: bool,
) -> str:
    """Return a remediation suffix for Python-incompatible artifacts."""
    if container_mode:
        return ""
    return (
        f"; run with Python {target_python} "
        f"(e.g. uvx --python {target_python} aws-glue-toolkit build ...) "
        "or use --mode container"
    )


def _check_requires_python(
    artifact: str,
    requires_python: str | None,
    target_python: str,
    *,
    container_mode: bool,
) -> None:
    """Reject ``artifact`` when ``requires_python`` excludes Glue Python.

    Checks ``major.minor.0``; ignores missing, empty, or unparsable values.
    """
    if not requires_python:
        return
    try:
        spec = SpecifierSet(requires_python)
    except InvalidSpecifier:
        return
    if Version(target_python) in spec:
        return
    hint = _python_remediation(target_python, container_mode=container_mode)
    msg = (
        f"{artifact} declares Requires-Python: {requires_python}, "
        f"incompatible with Glue Python {target_python}{hint}"
    )
    raise PipError(msg)


def _is_manylinux_tag_portable(
    platform: str,
    wheel_arch: str,
    max_glibc: tuple[int, int],
) -> bool:
    """Return whether ``platform`` is a compatible ``manylinux`` tag."""
    legacy_mins: dict[str, tuple[int, int]] = {
        f"manylinux2014_{wheel_arch}": _MIN_MANYLINUX_2014,
    }
    if wheel_arch == "x86_64":
        legacy_mins["manylinux2010_x86_64"] = _MIN_MANYLINUX_2010
        legacy_mins["manylinux1_x86_64"] = _MIN_MANYLINUX_1
    if (min_glibc := legacy_mins.get(platform)) is not None:
        return min_glibc <= max_glibc
    match = _MANYLINUX_PER_GLIBC_RE.match(platform)
    if match is None or match.group(3) != wheel_arch:
        return False
    tag_glibc = (int(match.group(1)), int(match.group(2)))
    return tag_glibc <= max_glibc


def _is_wheel_platform_portable(
    platform: str,
    wheel_arch: str,
    max_glibc: tuple[int, int],
    *,
    container_mode: bool,
) -> bool:
    """Return whether ``platform`` satisfies the target wheel policy."""
    if platform == "any" or (
        container_mode and platform == f"linux_{wheel_arch}"
    ):
        return True
    return _is_manylinux_tag_portable(platform, wheel_arch, max_glibc)


# --- Metadata inspection & validation helpers ---


def _is_top_level_metadata(member_name: str) -> bool:
    """Return whether ``member_name`` is a top-level dist-info METADATA."""
    parts = member_name.split("/")
    return (
        len(parts) == _METADATA_PATH_PARTS
        and parts[0].endswith(".dist-info")
        and parts[1] == "METADATA"
    )


def _read_wheel_requires_python(wheel_path: Path) -> str | None:
    """Read ``Requires-Python`` from a wheel's top-level ``METADATA``.

    Returns ``None`` when absent or unparsed; raises :exc:`PipError` on
    corrupt zips or missing/multiple top-level ``*.dist-info/METADATA``.
    """
    try:
        with ZipFile(wheel_path) as archive:
            matches = [
                name
                for name in archive.namelist()
                if _is_top_level_metadata(name)
            ]
            if len(matches) != 1:
                msg = (
                    f"wheel {wheel_path.name} must contain exactly one "
                    f"top-level *.dist-info/METADATA (found {len(matches)})"
                )
                raise PipError(msg)
            data = archive.read(matches[0])
    except (BadZipFile, KeyError, OSError) as err:
        msg = f"could not read metadata from wheel {wheel_path.name}: {err}"
        raise PipError(msg) from err
    raw, unparsed = parse_email(data)
    if "requires_python" in unparsed:
        return None
    return raw.get("requires_python")


def _parse_wheel_tags(wheel_path: Path) -> frozenset[Tag]:
    """Parse and return PEP 425 tags from ``wheel_path``'s filename."""
    try:
        _, _, _, tags = parse_wheel_filename(wheel_path.name)
    except InvalidWheelFilename as err:
        msg = f"invalid wheel filename {wheel_path.name}: {err}"
        raise PipError(msg) from err
    return tags


def _expected_platform_desc(policy: _WheelPolicy) -> str:
    """Return the human-readable allowed platform policy string."""
    wheel_arch = WHEEL_ARCH[policy.target_arch]
    prefix = (
        f"'any', 'linux_{wheel_arch}', or "
        if policy.container_mode
        else "'any' or "
    )
    glibc = _format_glibc(policy.max_glibc)
    return f"{prefix}manylinux '*_{wheel_arch}' (glibc <= {glibc})"


def _platform_tag_error(
    wheel_name: str,
    tags: frozenset[Tag],
    policy: _WheelPolicy,
) -> str:
    """Format the incompatible platform-tag error message."""
    mode = "container" if policy.container_mode else "host"
    platforms = ", ".join(sorted({tag.platform for tag in tags}))
    expected = _expected_platform_desc(policy)
    return (
        f"wheel {wheel_name} has platform tag(s) {platforms}; "
        f"expected {expected} for worker-arch={policy.target_arch!r} "
        f"in --mode {mode}"
    )


def _python_tag_error(
    wheel_name: str,
    tags: frozenset[Tag],
    policy: _WheelPolicy,
    *,
    has_py_abi_match: bool,
) -> str:
    """Format Python/ABI or mixed-tag incompatibility error message."""
    hint = _python_remediation(
        policy.target_python,
        container_mode=policy.container_mode,
    )
    if not has_py_abi_match:
        py_tags = ", ".join(
            sorted({f"{tag.interpreter}-{tag.abi}" for tag in tags}),
        )
        return (
            f"wheel {wheel_name} has Python/ABI tag(s) {py_tags}; "
            f"expected compatible tag for Glue Python "
            f"{policy.target_python}{hint}"
        )
    full_tags = ", ".join(sorted(str(tag) for tag in tags))
    expected = _expected_platform_desc(policy)
    return (
        f"wheel {wheel_name} has no single tag matching both platform "
        f"({expected}) and Glue Python {policy.target_python}; "
        f"got {full_tags}{hint}"
    )


def _check_wheel_tags(
    wheel_name: str,
    tags: frozenset[Tag],
    policy: _WheelPolicy,
) -> None:
    """Verify at least one tag matches both platform and Python/ABI policy.

    Checked jointly per tag so mixed-tag wheels cannot falsely pass.
    """
    wheel_arch = WHEEL_ARCH[policy.target_arch]
    platform_ok = {
        tag
        for tag in tags
        if _is_wheel_platform_portable(
            tag.platform,
            wheel_arch,
            policy.max_glibc,
            container_mode=policy.container_mode,
        )
    }
    py_abi_ok = {
        tag
        for tag in tags
        if (tag.interpreter, tag.abi) in policy.allowed_py_abis
    }
    if platform_ok & py_abi_ok:
        return
    if not platform_ok:
        raise PipError(_platform_tag_error(wheel_name, tags, policy))
    raise PipError(
        _python_tag_error(
            wheel_name,
            tags,
            policy,
            has_py_abi_match=bool(py_abi_ok),
        ),
    )


# --- Public API ---


def compatible_pip_platforms(
    wheel_arch: str,
    glibc: str,
) -> tuple[str, ...]:
    """Return ordered ``pip --platform`` tags up to ``glibc``.

    Args:
        wheel_arch: Target arch (``"x86_64"`` or ``"aarch64"``).
        glibc: Max target ``glibc`` (``major.minor``).

    Returns:
        Descending ``manylinux_2_<minor>_<arch>`` tags to ``2.17``, then
        ``manylinux2014_<arch>`` (plus ``manylinux2010``/``1`` on ``x86_64``).

    """
    max_glibc = _parse_glibc(glibc)
    tags = [
        f"manylinux_2_{minor}_{wheel_arch}"
        for minor in range(max_glibc[1], _MIN_MANYLINUX_2014[1] - 1, -1)
    ]
    tags.append(f"manylinux2014_{wheel_arch}")
    if wheel_arch == "x86_64":
        tags.extend(("manylinux2010_x86_64", "manylinux1_x86_64"))
    return tuple(tags)


def check_resolved_requires_python(
    packages: Sequence[ResolvedPackage],
    target_python: str,
) -> None:
    """Reject resolved host-mode packages excluding Glue Python.

    Checks ``major.minor.0``; ignores missing, empty, or unparsable specs.

    Args:
        packages: Resolved packages from ``pip install --dry-run --report``.
        target_python: Glue Python version (e.g. ``"3.11"``).

    Raises:
        PipError: A package declares an incompatible ``Requires-Python``.

    """
    for pkg in packages:
        _check_requires_python(
            f"{pkg.name}=={pkg.version}",
            pkg.requires_python,
            target_python,
            container_mode=False,
        )


def validate_wheels(
    destination: Path,
    runtime: GlueRuntimeMetadata,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> None:
    """Validate wheel files, tags, and ``Requires-Python`` metadata.

    Checks ``major.minor.0``; ignores missing, empty, or unparsable specs.

    Args:
        destination: Directory containing ``*.whl`` artifacts.
        runtime: Target Glue runtime metadata.
        target_arch: Target Glue worker CPU architecture.
        container_mode: Allow ``linux_<wheel_arch>`` tags when ``True``.

    Raises:
        PipError: Non-wheel artifact, bad metadata, or incompatible tag/spec.

    """
    policy = _build_wheel_policy(
        runtime,
        target_arch,
        container_mode=container_mode,
    )
    for entry in sorted(destination.iterdir()):
        if not entry.is_file() or entry.suffix != ".whl":
            msg = (
                "unexpected non-wheel artifact in wheels directory: "
                f"{entry.name}"
            )
            raise PipError(msg)
        tags = _parse_wheel_tags(entry)
        _check_wheel_tags(entry.name, tags, policy)
        _check_requires_python(
            f"wheel {entry.name}",
            _read_wheel_requires_python(entry),
            policy.target_python,
            container_mode=container_mode,
        )


def missing_wheel_pins(
    packages: Sequence[ResolvedPackage],
    destination: Path,
) -> list[str]:
    """Return sorted ``name==version`` pins missing from ``destination``.

    Args:
        packages: Resolved packages from ``pip install --dry-run --report``.
        destination: Directory with already-built ``*.whl`` files.

    Returns:
        Sorted ``name==version`` strings unmatched by PEP 503 name.

    """
    already = frozenset(
        canonicalize_name(parse_wheel_filename(path.name)[0])
        for path in destination.glob("*.whl")
    )
    return sorted(
        f"{pkg.name}=={pkg.version}"
        for pkg in packages
        if canonicalize_name(pkg.name) not in already
    )


def partition_pinned_wheels(
    destination: Path,
    pins: Mapping[str, str],
) -> tuple[list[Path], dict[str, str]]:
    """Split wheels under ``destination`` into Glue-pinned vs kept pins.

    Pure inspection: does not delete or modify files on disk.

    Args:
        destination: Directory containing validated ``*.whl`` artifacts.
        pins: Canonicalized Glue runtime ``name -> version`` pins.

    Returns:
        Tuple ``(to_remove, kept)`` where ``to_remove`` holds sorted wheel
        paths matching ``pins`` and ``kept`` maps remaining canonical names to
        version strings.

    """
    to_remove: list[Path] = []
    kept: dict[str, str] = {}
    for wheel_path in sorted(destination.glob("*.whl")):
        name, version, _, _ = parse_wheel_filename(wheel_path.name)
        if pins.get(name) == str(version):
            to_remove.append(wheel_path)
        else:
            kept[name] = str(version)
    return to_remove, kept
