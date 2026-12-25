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

    from aws_glue_toolkit.config import GlueJobProject, GlueRuntimeMetadata
    from aws_glue_toolkit.dependencies import GlueImagePinPolicy

__all__ = ["build"]


# --- Pure helpers ---


_MANYLINUX_LEGACY_PREFIXES = (
    "manylinux1_",
    "manylinux2010_",
    "manylinux2014_",
)
_MANYLINUX_PER_GLIBC_RE = re_compile(r"^manylinux_\d+_\d+_(.+)$")


def _platform_arch(pip_platform: str) -> str:
    """Extract the CPU architecture suffix from a ``manylinux*`` tag.

    Args:
        pip_platform: Target ``manylinux*`` wheel platform tag.

    Returns:
        Architecture suffix (e.g. ``"x86_64"``), or ``pip_platform`` if
        unrecognized.

    """
    for prefix in _MANYLINUX_LEGACY_PREFIXES:
        if pip_platform.startswith(prefix):
            return pip_platform.removeprefix(prefix)
    match = _MANYLINUX_PER_GLIBC_RE.match(pip_platform)
    return match.group(1) if match else pip_platform


def _is_container_platform_portable(platform: str, pip_platform: str) -> bool:
    """Return whether ``platform`` matches a worker-container wheel.

    Args:
        platform: Platform tag parsed from a built wheel filename.
        pip_platform: Target worker ``manylinux*`` platform tag.

    Returns:
        ``True`` for ``"any"``, ``pip_platform``, ``linux_<arch>``, or
        compatible ``manylinux*_<arch>`` tags.

    """
    if platform in {"any", pip_platform}:
        return True
    arch = _platform_arch(pip_platform)
    if platform == f"linux_{arch}":
        return True
    if any(
        platform == f"{prefix}{arch}" for prefix in _MANYLINUX_LEGACY_PREFIXES
    ):
        return True
    match = _MANYLINUX_PER_GLIBC_RE.match(platform)
    return match is not None and match.group(1) == arch


def _check_wheels_portable(
    destination: Path,
    pip_platform: str,
    *,
    container_mode: bool,
) -> None:
    """Validate platform tags of all wheels under ``destination``.

    Args:
        destination: Directory containing ``*.whl`` artifacts.
        pip_platform: Target Glue worker wheel platform tag.
        container_mode: Allow ``linux_<arch>`` and ``manylinux*_<arch>`` tags
            produced inside the worker container when ``True``.

    Raises:
        PipError: Any wheel has an incompatible platform tag.

    """
    mode = "container" if container_mode else "host"
    arch = _platform_arch(pip_platform)
    for wheel_path in sorted(destination.glob("*.whl")):
        _, _, _, tags = parse_wheel_filename(wheel_path.name)
        platforms = frozenset(tag.platform for tag in tags)
        portable = (
            any(
                _is_container_platform_portable(platform, pip_platform)
                for platform in platforms
            )
            if container_mode
            else ("any" in platforms or pip_platform in platforms)
        )
        if portable:
            continue
        expected = (
            f"'any', {pip_platform!r}, 'linux_{arch}', or manylinux '*_{arch}'"
            if container_mode
            else f"'any' or {pip_platform!r}"
        )
        msg = (
            f"wheel {wheel_path.name} has platform tag(s) "
            f"{', '.join(sorted(platforms))}; "
            f"expected {expected} for --mode {mode}"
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
) -> None:
    """Download a binary wheel for ``pin``, or build it from sdist."""
    pin_in = work / "pin.in"
    _ = pin_in.write_text(pin + "\n", encoding="utf-8")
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
                "--platform",
                runtime.pip_platform,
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
) -> None:
    """Resolve and bundle portable wheels using host pip."""
    specs = rewrite_dependencies_for_host(job.dependencies, job.project_dir)
    with pip_workspace(specs, policy.constraint_pins) as work:
        _build_direct_url_wheels(work, destination, specs)
        report = _resolve_package_versions(work)
        for pin in _missing_wheel_pins(report, destination):
            _download_or_build_wheel(work, destination, pin, job.runtime)


# --- Public entry ---


def build(
    job: GlueJobProject,
    *,
    mode: Literal["host", "container"],
) -> Path:
    """Build dependencies and gluewheels zips under ``job.project_dir``.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        mode: ``"host"`` uses local pip; ``"container"`` builds wheels in the
            worker-arch Glue Docker image.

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
    container_mode = mode == "container"
    destination = job.project_dir / job.gluewheels_zip_filename
    with container_temp_dir(
        container_writable=container_mode,
        subdir="wheels",
    ) as wheels_dir:
        if container_mode:
            build_wheels_in_container(job, wheels_dir)
        else:
            _bundle_host_wheels(job, policy, wheels_dir)
        _check_wheels_portable(
            wheels_dir,
            job.runtime.pip_platform,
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
    return job.project_dir
