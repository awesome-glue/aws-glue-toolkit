"""Build zip artifacts and wheels for ``gtk build``.

Handles ``{name}-{version}.dependencies.zip`` and
``{name}-{version}.gluewheels.zip``, host cross-platform wheel resolution,
and container handoff to
:func:`aws_glue_toolkit.docker.build_wheels_in_container`.
"""

from __future__ import annotations

from json import loads
from re import compile as re_compile
from subprocess import run as subprocess_run  # nosec B404
from sys import executable
from typing import TYPE_CHECKING, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import canonicalize_name, parse_wheel_filename

from aws_glue_toolkit.config import resolve_worker_arch, wheel_arch_for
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
    from pathlib import Path

    from aws_glue_toolkit.config import (
        GlueJobProject,
        GlueRuntimeMetadata,
        WorkerArch,
    )
    from aws_glue_toolkit.dependencies import GlueImagePinPolicy

__all__ = ["build"]


# --- Pure helpers ---


_MANYLINUX_PER_GLIBC_RE = re_compile(r"^manylinux_(\d+)_(\d+)_(.+)$")
_GLIBC_PARTS = 2
_MANYLINUX_GLIBC_MAJOR = 2
_MIN_MANYLINUX_2014: tuple[int, int] = (2, 17)
_MIN_MANYLINUX_2010: tuple[int, int] = (2, 12)
_MIN_MANYLINUX_1: tuple[int, int] = (2, 5)


def _parse_glibc(glibc: str) -> tuple[int, int]:
    """Parse a ``major.minor`` glibc string into an integer tuple.

    Args:
        glibc: glibc version string such as ``"2.34"``.

    Returns:
        ``(major, minor)`` integer pair.

    Raises:
        ValueError: ``glibc`` is not a ``major.minor`` digit string.

    """
    parts = glibc.split(".")
    if len(parts) != _GLIBC_PARTS or not all(p.isdigit() for p in parts):
        msg = f"invalid glibc version: {glibc!r}"
        raise ValueError(msg)
    return int(parts[0]), int(parts[1])


def _compatible_pip_platforms(
    wheel_arch: str,
    max_glibc: tuple[int, int],
) -> tuple[str, ...]:
    """Return ordered ``pip --platform`` tags up to ``max_glibc``.

    Args:
        wheel_arch: PEP 600 architecture tag (``"x86_64"`` or ``"aarch64"``).
        max_glibc: Maximum target ``(major, minor)`` glibc version.

    Returns:
        Contiguous ``manylinux_2_*`` tags down to ``2_17``, plus legacy
        aliases compatible with ``wheel_arch`` and ``max_glibc``.

    Raises:
        ValueError: ``max_glibc`` is older than ``manylinux2014`` (``2.17``)
            or has an unsupported major version.

    """
    if max_glibc[0] != _MANYLINUX_GLIBC_MAJOR or (
        max_glibc < _MIN_MANYLINUX_2014
    ):
        msg = f"unsupported max glibc for manylinux tags: {max_glibc!r}"
        raise ValueError(msg)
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


def _check_wheels_portable(
    destination: Path,
    runtime: GlueRuntimeMetadata,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> None:
    """Validate platform tags of all wheels under ``destination``.

    Args:
        destination: Directory containing ``*.whl`` artifacts.
        runtime: Target Glue runtime metadata providing ``glibc``.
        target_arch: Target Glue worker CPU architecture.
        container_mode: Allow ``linux_<wheel_arch>`` tags produced inside the
            target Glue container when ``True``.

    Raises:
        PipError: Any wheel has no compatible platform tag.

    """
    mode = "container" if container_mode else "host"
    wheel_arch = wheel_arch_for(target_arch)
    max_glibc = _parse_glibc(runtime.glibc)
    for wheel_path in sorted(destination.glob("*.whl")):
        _, _, _, tags = parse_wheel_filename(wheel_path.name)
        platforms = frozenset(tag.platform for tag in tags)
        portable = any(
            _is_wheel_platform_portable(
                platform,
                wheel_arch,
                max_glibc,
                container_mode=container_mode,
            )
            for platform in platforms
        )
        if portable:
            continue
        prefix = (
            f"'any', 'linux_{wheel_arch}', or "
            if container_mode
            else "'any' or "
        )
        expected = (
            f"{prefix}manylinux '*_{wheel_arch}' (glibc <= {runtime.glibc})"
        )
        msg = (
            f"wheel {wheel_path.name} has platform tag(s) "
            f"{', '.join(sorted(platforms))}; expected {expected} "
            f"for worker_arch={target_arch!r} in --mode {mode}"
        )
        raise PipError(msg)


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


def _resolve_package_versions(work: Path) -> dict[str, str]:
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
    return {
        item["metadata"]["name"]: item["metadata"]["version"]
        for item in data["install"]
    }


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
    _ = direct_in.write_text("\n".join(url_specs), encoding="utf-8")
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
) -> None:
    """Download one pin without platform tags and build a wheel from sdist."""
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
            "--no-cache-dir",
        ],
    )
    for sdist in sorted(destination.glob("*.tar.gz")):
        _run_host_pip(
            [
                "wheel",
                "--no-deps",
                "--wheel-dir",
                str(destination),
                "--no-cache-dir",
                str(sdist),
            ],
        )
        sdist.unlink()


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
    platforms = _compatible_pip_platforms(
        wheel_arch_for(target_arch),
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
                "".join(runtime.core_engines.python.split(".")),
                "--only-binary=:all:",
                "--no-cache-dir",
            ],
        )
    except PipError as err:
        detail = f"{err.stderr or ''}{err.stdout or ''}{err}".lower()
        if "no matching distribution found" not in detail:
            raise
        _build_wheel_from_sdist(work, destination, pin_in)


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
        report = _resolve_package_versions(work)
        for pin in _missing_wheel_pins(report, destination):
            _download_or_build_wheel(
                work,
                destination,
                pin,
                job.runtime,
                target_arch,
            )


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
        _ = (wheels_dir / "requirements.txt").write_text(
            requirements,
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
        target_arch: Target Glue worker CPU architecture.

    Returns:
        ``job.project_dir``.

    Raises:
        UnsupportedWorkerArchError: ``target_arch`` is not supported by
            ``job.runtime``.
        OSError: Host zip I/O failed.
        PipError: Wheel resolution or bundling failed.
        RequirementPreparationError: A dependency spec could not be prepared.
        DockerError: Docker is unavailable or failed in container mode.

    """
    resolved_arch = resolve_worker_arch(job.runtime, target_arch)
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
        resolved_arch,
        container_mode=mode == "container",
    )
    return job.project_dir
