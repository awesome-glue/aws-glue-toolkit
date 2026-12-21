"""Build zip artifacts and wheels for ``gtk build``.

Handles ``{name}-{version}.dependencies.zip`` and
``{name}-{version}.gluewheels.zip``, host cross-platform wheel resolution,
and container handoff to
:func:`aws_glue_toolkit.docker.build_wheels_in_container`.
Imports no Docker mount constants.
"""

from __future__ import annotations

from contextlib import contextmanager
from json import loads
from pathlib import Path
from subprocess import run as subprocess_run  # nosec B404
from sys import executable
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import canonicalize_name, parse_wheel_filename

from aws_glue_toolkit.deps import (
    PipError,
    glue_image_pin_policy,
    parse_requirement,
    pip_error_from_returncode,
    pip_workspace,
    resolve_file_deps,
)
from aws_glue_toolkit.docker import build_wheels_in_container

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from aws_glue_toolkit.config import GlueJobProject, GlueRuntimeMetadata
    from aws_glue_toolkit.deps import GlueImagePinPolicy

__all__ = ["build"]


# --- Pure helpers ---


def _check_wheels_portable(dest: Path, pip_platform: str) -> None:
    """Raise :exc:`PipError` if any wheel in ``dest`` is not portable."""
    for wheel_path in sorted(dest.glob("*.whl")):
        _, _, _, tags = parse_wheel_filename(wheel_path.name)
        platforms = frozenset(tag.platform for tag in tags)
        if "any" in platforms or pip_platform in platforms:
            continue
        msg = (
            f"wheel {wheel_path.name} has platform tag(s) "
            f"{', '.join(sorted(platforms))}; "
            f"expected 'any' or {pip_platform!r} for --mode host"
        )
        raise PipError(msg)


def _pins_missing_from_dest(
    report: Mapping[str, str],
    dest: Path,
) -> list[str]:
    """Return report pins that have no matching wheel in ``dest``."""
    already = frozenset(
        canonicalize_name(parse_wheel_filename(path.name)[0])
        for path in dest.glob("*.whl")
    )
    return [
        f"{name}=={version}"
        for name, version in sorted(report.items())
        if canonicalize_name(name) not in already
    ]


def _omit_pinned_wheels(
    dest: Path,
    pins: Mapping[str, str],
) -> dict[str, str]:
    """Delete Glue-pinned wheels in ``dest``; return kept name -> version."""
    kept: dict[str, str] = {}
    for wheel_path in dest.glob("*.whl"):
        name, version, _, _ = parse_wheel_filename(wheel_path.name)
        if pins.get(name) == str(version):
            wheel_path.unlink()
        else:
            kept[name] = str(version)
    return kept


# --- Zip artifacts ---


def build_dependencies_zip(
    source_dir: Path,
    entry_script: Path,
    destination: Path,
) -> None:
    """Zip every ``.py`` file under ``source_dir`` except ``entry_script``."""
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for path in source_dir.rglob("*.py"):
            if path == entry_script:
                continue
            archive.write(path, arcname=str(path.relative_to(source_dir)))


def _write_dir_zip(root: Path, destination: Path) -> None:
    """Write every file under ``root`` into ``destination`` zip."""
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for path in (p for p in root.rglob("*") if p.is_file()):
            archive.write(path, arcname=path.relative_to(root))


@contextmanager
def stage_gluewheels_zip(
    destination: Path,
    *,
    container_writable: bool = False,
) -> Generator[Path, None, None]:
    """Stage ``wheels/`` in a temp directory and zip the tree on exit.

    Sets ``0o755`` / ``0o777`` permissions only when ``container_writable`` is
    true so host-only builds keep private temp-directory permissions.
    """
    with TemporaryDirectory() as tmp:
        staging_root = Path(tmp)
        wheels_dir = staging_root / "wheels"
        wheels_dir.mkdir()
        if container_writable:
            staging_root.chmod(0o755)
            wheels_dir.chmod(0o777)

        yield wheels_dir
        _write_dir_zip(staging_root, destination)


def write_gluewheels_tree(
    wheels_dir: Path,
    packages: Mapping[str, str],
) -> None:
    """Write ``wheels/requirements.txt`` from resolved package pins."""
    text = "\n".join(
        f"{name}=={version}" for name, version in sorted(packages.items())
    )
    _ = (wheels_dir / "requirements.txt").write_text(text, encoding="utf-8")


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
    except OSError as exc:
        raise PipError(str(exc)) from exc

    if result.returncode != 0:
        raise pip_error_from_returncode(
            result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )


def _dry_run_install_report(work: Path) -> dict[str, str]:
    """Run ``pip install --dry-run --report``; return name -> version."""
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


def _wheel_direct_url_deps(
    work: Path,
    dest: Path,
    specs: Sequence[str],
) -> None:
    """Wheel every path/VCS dependency in ``specs`` into ``dest``."""
    url_specs = tuple(
        spec
        for spec in specs
        if (req := parse_requirement(spec)) is not None and req.url is not None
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
            str(dest),
            "--no-cache-dir",
        ],
    )


def _wheel_pin_from_sdist(work: Path, dest: Path, pin_in: Path) -> None:
    """Download one pin without platform tags and wheel any sdist."""
    _run_host_pip(
        [
            "download",
            "--no-deps",
            "--requirement",
            str(pin_in),
            "--constraint",
            str(work / "constraints.txt"),
            "--dest",
            str(dest),
            "--no-cache-dir",
        ],
    )
    for sdist in sorted(dest.glob("*.tar.gz")):
        _run_host_pip(
            [
                "wheel",
                "--no-deps",
                "--wheel-dir",
                str(dest),
                "--no-cache-dir",
                str(sdist),
            ],
        )
        sdist.unlink()


def _ensure_pin_wheel(
    work: Path,
    dest: Path,
    pin: str,
    runtime: GlueRuntimeMetadata,
) -> None:
    """Download a binary wheel for ``pin`` or fall back to sdist -> wheel."""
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
                str(dest),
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
        _wheel_pin_from_sdist(work, dest, pin_in)


def _bundle_host_wheels(
    job: GlueJobProject,
    policy: GlueImagePinPolicy,
    dest: Path,
) -> None:
    """Resolve and bundle portable wheels using host pip."""
    specs = resolve_file_deps(job.dependencies, job.project_dir)
    with pip_workspace(specs, policy.constraint_pins) as work:
        _wheel_direct_url_deps(work, dest, specs)
        report = _dry_run_install_report(work)
        for pin in _pins_missing_from_dest(report, dest):
            _ensure_pin_wheel(work, dest, pin, job.runtime)
        _check_wheels_portable(dest, job.runtime.pip_platform)


# --- Public entry ---


def _assemble_gluewheels(
    job: GlueJobProject,
    policy: GlueImagePinPolicy,
    wheels_dir: Path,
    *,
    container_mode: bool,
) -> None:
    """Populate ``wheels_dir``, omit image pins, and write requirements."""
    if container_mode:
        build_wheels_in_container(job, wheels_dir)
    else:
        _bundle_host_wheels(job, policy, wheels_dir)
    kept = _omit_pinned_wheels(wheels_dir, policy.omit_pins)
    write_gluewheels_tree(wheels_dir, kept)


def build(
    job: GlueJobProject,
    *,
    mode: Literal["host", "container"],
) -> Path:
    """Build dependencies and gluewheels zips under ``job.project_dir``.

    Raises:
        OSError: Host zip I/O failed.
        PipError: Wheel resolution or bundling failed.
        RequirementPreparationError: A dependency spec could not be prepared.
        DockerError: Docker is unavailable or failed in container mode.

    """
    build_dependencies_zip(
        job.source_dir,
        job.script,
        job.project_dir / job.dependencies_zip_filename,
    )
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    container_mode = mode == "container"
    with stage_gluewheels_zip(
        job.project_dir / job.gluewheels_zip_filename,
        container_writable=container_mode,
    ) as wheels_dir:
        _assemble_gluewheels(
            job,
            policy,
            wheels_dir,
            container_mode=container_mode,
        )
    return job.project_dir
