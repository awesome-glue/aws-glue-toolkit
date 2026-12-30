"""Build zip artifacts and wheels for ``gtk build``.

Handles ``{name}-{version}.dependencies.zip`` and
``{name}-{version}.gluewheels.zip``, host cross-platform wheel resolution,
and container handoff to
:func:`aws_glue_toolkit.docker.build_wheels_in_container`. Pure wheel rules
live in :mod:`aws_glue_toolkit.wheels`.
"""

from __future__ import annotations

from json import loads
from pathlib import Path
from shutil import move
from subprocess import run as subprocess_run  # nosec B404
from sys import executable
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import canonicalize_name

from aws_glue_toolkit.config import WHEEL_ARCH
from aws_glue_toolkit.dependencies import (
    PipError,
    glue_image_pin_policy,
    parse_requirement,
    pip_error_from_returncode,
    rewrite_dependencies_for_host,
)
from aws_glue_toolkit.docker import build_wheels_in_container
from aws_glue_toolkit.wheels import (
    ResolvedPackage,
    check_resolved_requires_python,
    compatible_pip_platforms,
    missing_wheel_pins,
    partition_pinned_wheels,
    validate_wheels,
)
from aws_glue_toolkit.workspace import pip_workspace, private_temp_dir

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from aws_glue_toolkit.config import (
        GlueJobProject,
        GlueRuntimeMetadata,
        WorkerArch,
    )
    from aws_glue_toolkit.dependencies import GlueImagePinPolicy

__all__ = ["build"]


# --- Zip artifacts ---


def _zip_directory(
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


def _resolve_package_versions(work: Path) -> list[ResolvedPackage]:
    """Resolve ``requirements.in`` via dry-run pip report without checking."""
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
    return [
        ResolvedPackage(
            name=str(item["metadata"]["name"]),
            version=str(item["metadata"]["version"]),
            requires_python=item["metadata"].get("requires_python"),
        )
        for item in data["install"]
    ]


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


def _build_wheel_from_source(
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
    """Download a binary wheel for ``pin``, or build it from source."""
    pin_in = work / "pin.in"
    _ = pin_in.write_text(pin + "\n", encoding="utf-8")
    package_name = str(canonicalize_name(pin.partition("==")[0]))
    platforms = compatible_pip_platforms(
        WHEEL_ARCH[target_arch],
        runtime.glibc,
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
        _build_wheel_from_source(work, destination, pin_in, package_name)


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
        resolved = _resolve_package_versions(work)
        check_resolved_requires_python(
            resolved,
            job.runtime.core_engines.python,
        )
        for pin in missing_wheel_pins(resolved, destination):
            _download_or_build_wheel(
                work,
                destination,
                pin,
                job.runtime,
                target_arch,
            )


# --- Gluewheels packaging ---


def _package_gluewheels(
    job: GlueJobProject,
    policy: GlueImagePinPolicy,
    target_arch: WorkerArch,
    *,
    container_mode: bool,
) -> None:
    """Bundle, validate, prune, and zip wheels into ``gluewheels.zip``."""
    destination = job.project_dir / job.gluewheels_zip_filename
    with private_temp_dir(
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
        validate_wheels(
            wheels_dir,
            job.runtime,
            target_arch,
            container_mode=container_mode,
        )
        to_remove, kept = partition_pinned_wheels(wheels_dir, policy.omit_pins)
        for wheel_path in to_remove:
            wheel_path.unlink()
        requirements = "\n".join(
            f"{name}=={version}" for name, version in sorted(kept.items())
        )
        content = f"{requirements}\n" if requirements else ""
        _ = (wheels_dir / "requirements.txt").write_text(
            content,
            encoding="utf-8",
        )
        _zip_directory(wheels_dir.parent, destination)


# --- Public entry ---


def build(
    job: GlueJobProject,
    *,
    mode: Literal["host", "container"],
    target_arch: WorkerArch,
) -> Path:
    """Build dependencies and gluewheels zips under ``job.project_dir``.

    Assumes ``job`` was validated by ``load_pyproject`` (does not re-check
    that ``source`` or ``script`` exists).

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
        DependencySpecError: A dependency spec could not be prepared.
        DockerError: Docker is unavailable or failed in container mode.

    """
    _zip_directory(
        job.source_dir,
        job.project_dir / job.dependencies_zip_filename,
        pattern="*.py",
        exclude={job.script},
    )
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    _package_gluewheels(
        job,
        policy,
        target_arch,
        container_mode=mode == "container",
    )
    return job.project_dir
