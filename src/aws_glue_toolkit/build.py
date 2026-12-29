"""Build zip artifacts and wheels for ``gtk build``.

Handles ``{name}-{version}.dependencies.zip`` and
``{name}-{version}.gluewheels.zip``, host cross-platform wheel resolution,
and container handoff to
:func:`aws_glue_toolkit.docker.build_wheels_in_container`.
"""

from __future__ import annotations

from dataclasses import dataclass
from json import loads
from pathlib import Path
from re import compile as re_compile
from shutil import move
from subprocess import run as subprocess_run  # nosec B404
from sys import executable
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Final, Literal
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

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
from aws_glue_toolkit.dependencies import (
    PipError,
    glue_image_pin_policy,
    parse_requirement,
    pip_error_from_returncode,
    rewrite_dependencies_for_host,
)
from aws_glue_toolkit.docker import build_wheels_in_container
from aws_glue_toolkit.workspace import container_temp_dir, pip_workspace

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from packaging.tags import Tag

    from aws_glue_toolkit.config import (
        GlueJobProject,
        GlueRuntimeMetadata,
        WorkerArch,
    )
    from aws_glue_toolkit.dependencies import GlueImagePinPolicy

__all__ = ["build"]


# --- Pure helpers ---


_MANYLINUX_PER_GLIBC_RE = re_compile(r"^manylinux_(\d+)_(\d+)_(.+)$")
_MIN_MANYLINUX_2014: tuple[int, int] = (2, 17)
_MIN_MANYLINUX_2010: tuple[int, int] = (2, 12)
_MIN_MANYLINUX_1: tuple[int, int] = (2, 5)
_METADATA_PATH_PARTS: Final[int] = 2


@dataclass(frozen=True, slots=True, kw_only=True)
class _WheelPolicy:
    """Target platform, glibc, and Python tag policy for wheel checks."""

    wheel_arch: str
    target_arch: WorkerArch
    max_glibc: tuple[int, int]
    glibc_str: str
    target_python: str
    allowed_py_abis: frozenset[tuple[str, str]]
    container_mode: bool


def _parse_glibc(glibc: str) -> tuple[int, int]:
    """Parse a bundled ``major.minor`` glibc string into an integer pair."""
    major, minor = glibc.split(".")
    return int(major), int(minor)


def _parse_python_minor(python_version: str) -> tuple[int, int]:
    """Parse a ``major.minor`` Python version string into integers."""
    major, minor, *_ = python_version.split(".")
    return int(major), int(minor)


def _allowed_python_abis(
    target_python: str,
) -> frozenset[tuple[str, str]]:
    """Return allowed ``(interpreter, abi)`` tag pairs for Glue Python."""
    major, minor = _parse_python_minor(target_python)
    version = (major, minor)
    interpreter = f"cp{major}{minor}"
    abis = (interpreter, "abi3", "none")
    return frozenset(
        (tag.interpreter, tag.abi)
        for tag in (
            *cpython_tags(
                python_version=version,
                abis=abis,
                platforms=("any",),
            ),
            *compatible_tags(
                python_version=version,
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
    target_python = runtime.core_engines.python
    return _WheelPolicy(
        wheel_arch=WHEEL_ARCH[target_arch],
        target_arch=target_arch,
        max_glibc=_parse_glibc(runtime.glibc),
        glibc_str=runtime.glibc,
        target_python=target_python,
        allowed_py_abis=_allowed_python_abis(target_python),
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
    """Reject ``artifact`` when ``requires_python`` excludes Glue Python."""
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


def _compatible_pip_platforms(
    wheel_arch: str,
    max_glibc: tuple[int, int],
) -> tuple[str, ...]:
    """Return ordered ``pip --platform`` tags up to ``max_glibc``."""
    tags = [
        f"manylinux_2_{minor}_{wheel_arch}"
        for minor in range(max_glibc[1], _MIN_MANYLINUX_2014[1] - 1, -1)
    ]
    tags.append(f"manylinux2014_{wheel_arch}")
    if wheel_arch == "x86_64":
        tags.extend(("manylinux2010_x86_64", "manylinux1_x86_64"))
    return tuple(tags)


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


def _is_top_level_metadata(member_name: str) -> bool:
    """Return whether ``member_name`` is a top-level dist-info METADATA."""
    parts = member_name.split("/")
    return (
        len(parts) == _METADATA_PATH_PARTS
        and parts[0].endswith(".dist-info")
        and parts[1] == "METADATA"
    )


def _read_wheel_requires_python(wheel_path: Path) -> str | None:
    """Read ``Requires-Python`` from a wheel's top-level ``METADATA``."""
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
    prefix = (
        f"'any', 'linux_{policy.wheel_arch}', or "
        if policy.container_mode
        else "'any' or "
    )
    return (
        f"{prefix}manylinux '*_{policy.wheel_arch}' "
        f"(glibc <= {policy.glibc_str})"
    )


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
        f"expected {expected} for worker_arch={policy.target_arch!r} "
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
    """Verify at least one tag matches both platform and Python/ABI policy."""
    platform_ok = {
        tag
        for tag in tags
        if _is_wheel_platform_portable(
            tag.platform,
            policy.wheel_arch,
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


def _check_wheels_portable(
    destination: Path,
    runtime: GlueRuntimeMetadata,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> None:
    """Validate wheel files, tags, and ``Requires-Python`` metadata.

    Args:
        destination: Directory containing ``*.whl`` artifacts.
        runtime: Target Glue runtime metadata providing ``glibc`` and Python.
        target_arch: Target Glue worker CPU architecture.
        container_mode: Allow ``linux_<wheel_arch>`` tags produced inside the
            target Glue container when ``True``.

    Raises:
        PipError: A non-wheel artifact, corrupt metadata, incompatible tag,
            or incompatible ``Requires-Python`` was found.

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


def _missing_wheel_pins(
    report: Mapping[str, str],
    destination: Path,
) -> list[str]:
    """Return ``name==version`` pins missing from ``destination``."""
    already = frozenset(
        canonicalize_name(parse_wheel_filename(path.name)[0])
        for path in destination.glob("*.whl")
    )
    return [
        f"{name}=={version}"
        for name, version in sorted(report.items())
        if canonicalize_name(name) not in already
    ]


def _omit_pinned_wheels(
    destination: Path,
    pins: Mapping[str, str],
) -> dict[str, str]:
    """Delete Glue-pinned wheels in ``destination``; return kept pins."""
    kept: dict[str, str] = {}
    for wheel_path in destination.glob("*.whl"):
        name, version, _, _ = parse_wheel_filename(wheel_path.name)
        if pins.get(name) == str(version):
            wheel_path.unlink()
        else:
            kept[name] = str(version)
    return kept


# --- Zip artifacts ---


def _write_zip(
    root: Path,
    destination: Path,
    *,
    pattern: str = "*",
    exclude: Collection[Path] = (),
) -> None:
    """Zip files matching ``pattern`` under ``root`` into ``destination``."""
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for path in root.rglob(pattern):
            if path.is_file() and path not in exclude:
                archive.write(path, arcname=path.relative_to(root))


# --- Host pip wheel pipeline ---


def _run_host_pip(args: Sequence[str]) -> None:
    """Run ``python -m pip`` on the host; wrap failures as :exc:`PipError`."""
    try:
        result = subprocess_run(  # noqa: S603
            [executable, "-m", "pip", *args],
            check=False,
            capture_output=True,
            text=True,
            shell=False,
        )  # nosec B603
    except OSError as err:
        raise PipError(str(err)) from err

    if result.returncode != 0:
        raise pip_error_from_returncode(
            result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )


def _resolve_package_versions(
    work: Path,
    runtime: GlueRuntimeMetadata,
) -> dict[str, str]:
    """Resolve ``requirements.in`` to ``name -> version`` via dry-run pip."""
    report_path = work / "report.json"
    _run_host_pip(
        [
            "install",
            "--requirement",
            str(work / "requirements.in"),
            "--constraint",
            str(work / "constraints.txt"),
            "--dry-run",
            "--ignore-installed",
            "--quiet",
            "--report",
            str(report_path),
        ],
    )
    data = loads(report_path.read_text(encoding="utf-8"))
    resolved: dict[str, str] = {}
    for item in data["install"]:
        metadata = item["metadata"]
        name = str(metadata["name"])
        version = str(metadata["version"])
        _check_requires_python(
            f"{name}=={version}",
            metadata.get("requires_python"),
            runtime.core_engines.python,
            container_mode=False,
        )
        resolved[name] = version
    return resolved


def _build_direct_url_wheels(
    work: Path,
    destination: Path,
    specs: Sequence[str],
) -> None:
    """Build wheels for path/VCS dependencies in ``specs``."""
    url_specs = tuple(
        spec
        for spec in specs
        if (requirement := parse_requirement(spec)) is not None
        and requirement.url is not None
    )
    if not url_specs:
        return
    direct_in = work / "direct.in"
    _ = direct_in.write_text("\n".join(url_specs) + "\n", encoding="utf-8")
    _run_host_pip(
        [
            "wheel",
            "--no-deps",
            "--requirement",
            str(direct_in),
            "--constraint",
            str(work / "constraints.txt"),
            "--wheel-dir",
            str(destination),
            "--no-cache-dir",
        ],
    )


def _build_wheel_from_sdist(
    work: Path,
    destination: Path,
    pin_in: Path,
    package_name: str,
) -> None:
    """Build one pin from source in an isolated temporary directory."""
    with TemporaryDirectory(dir=work) as temp_dir:
        temp_path = Path(temp_dir)
        # Scope --no-binary to package_name so PEP 517 build deps can still
        # use binary wheels.
        _run_host_pip(
            [
                "wheel",
                "--no-deps",
                "--no-binary",
                package_name,
                "--requirement",
                str(pin_in),
                "--constraint",
                str(work / "constraints.txt"),
                "--wheel-dir",
                str(temp_path),
                "--no-cache-dir",
            ],
        )
        built = sorted(temp_path.glob("*.whl"))
        if not built:
            msg = f"no wheel built from source for {package_name}"
            raise PipError(msg)
        for wheel in built:
            _ = move(str(wheel), str(destination / wheel.name))


def _download_or_build_wheel(
    work: Path,
    destination: Path,
    pin: str,
    runtime: GlueRuntimeMetadata,
    target_arch: WorkerArch,
) -> None:
    """Download a binary wheel for ``pin``, or build it from sdist."""
    pin_in = work / "pin.in"
    _ = pin_in.write_text(pin + "\n", encoding="utf-8")
    package_name = str(canonicalize_name(pin.partition("==")[0]))
    platforms = _compatible_pip_platforms(
        WHEEL_ARCH[target_arch],
        _parse_glibc(runtime.glibc),
    )
    platform_flags = [
        flag for tag in platforms for flag in ("--platform", tag)
    ]
    try:
        _run_host_pip(
            [
                "download",
                "--no-deps",
                "--requirement",
                str(pin_in),
                "--constraint",
                str(work / "constraints.txt"),
                "--dest",
                str(destination),
                *platform_flags,
                "--python-version",
                runtime.core_engines.python,
                "--only-binary=:all:",
                "--no-cache-dir",
            ],
        )
    except PipError as err:
        # pip emits this text for missing binary wheels, Requires-Python
        # mismatches, and exhausted network retries (all still fail with 65).
        detail = f"{err.stderr or ''}{err.stdout or ''}{err}".lower()
        if "no matching distribution found" not in detail:
            raise
        _build_wheel_from_sdist(work, destination, pin_in, package_name)


def _bundle_host_wheels(
    job: GlueJobProject,
    policy: GlueImagePinPolicy,
    destination: Path,
    target_arch: WorkerArch,
) -> None:
    """Resolve and bundle portable wheels using host pip."""
    specs = rewrite_dependencies_for_host(job.dependencies, job.project_dir)
    with pip_workspace(specs, policy.constraint_pins) as work:
        _build_direct_url_wheels(work, destination, specs)
        report = _resolve_package_versions(work, job.runtime)
        for pin in _missing_wheel_pins(report, destination):
            _download_or_build_wheel(
                work,
                destination,
                pin,
                job.runtime,
                target_arch,
            )


# --- Gluewheels packaging ---


def _write_gluewheels_zip(
    job: GlueJobProject,
    policy: GlueImagePinPolicy,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> None:
    """Bundle, validate, prune, and zip wheels into ``gluewheels.zip``."""
    destination = job.project_dir / job.gluewheels_zip_filename
    with container_temp_dir(
        container_writable=container_mode,
        subdir="wheels",
    ) as wheels_dir:
        if container_mode:
            build_wheels_in_container(
                job,
                wheels_dir,
                target_arch=target_arch,
            )
        else:
            _bundle_host_wheels(job, policy, wheels_dir, target_arch)
        _check_wheels_portable(
            wheels_dir,
            job.runtime,
            target_arch,
            container_mode=container_mode,
        )
        kept = _omit_pinned_wheels(wheels_dir, policy.omit_pins)
        requirements = "\n".join(
            f"{name}=={version}" for name, version in sorted(kept.items())
        )
        content = f"{requirements}\n" if requirements else ""
        _ = (wheels_dir / "requirements.txt").write_text(
            content,
            encoding="utf-8",
        )
        _write_zip(wheels_dir.parent, destination)


# --- Public entry ---


def build(
    job: GlueJobProject,
    *,
    mode: Literal["host", "container"],
    target_arch: WorkerArch,
) -> Path:
    """Build dependencies and gluewheels zips under ``job.project_dir``.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        mode: ``"host"`` uses local pip; ``"container"`` builds wheels in the
            target-architecture Glue Docker image.
        target_arch: Validated target Glue worker CPU architecture.

    Returns:
        ``job.project_dir``.

    Raises:
        OSError: Host zip I/O failed.
        PipError: Wheel resolution or bundling failed.
        RequirementPreparationError: A dependency spec could not be prepared.
        DockerError: Docker is unavailable or failed in container mode.

    """
    _write_zip(
        job.source_dir,
        job.project_dir / job.dependencies_zip_filename,
        pattern="*.py",
        exclude={job.script},
    )
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    _write_gluewheels_zip(
        job,
        policy,
        target_arch,
        container_mode=mode == "container",
    )
    return job.project_dir
