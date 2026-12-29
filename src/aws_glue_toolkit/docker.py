"""Docker container launcher and exit-code translation for AWS Glue.

Prepares a workspace bundle (via :mod:`aws_glue_toolkit.workspace`), writes
``manifest.json``, mounts :mod:`aws_glue_toolkit.container` read-only, invokes
``docker run``, and translates exit codes consistently across
``build --mode container``, ``run``, and ``run_tests``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import as_file, files
from json import dumps, loads
from pathlib import Path
from shutil import which
from subprocess import run as subprocess_run  # nosec B404
from typing import TYPE_CHECKING, Literal, NoReturn, cast

from aws_glue_toolkit.config import DOCKER_PLATFORM, JobConfigError
from aws_glue_toolkit.dependencies import (
    PipError,
    glue_image_pin_policy,
    pip_error_from_returncode,
)
from aws_glue_toolkit.workspace import (
    DEPS_TAR_NAME,
    PIP_CONF_NAME,
    StagedWorkspace,
    container_pip_workspace,
    private_temp_dir,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from subprocess import CompletedProcess  # nosec B404

    from aws_glue_toolkit.config import GlueJobProject, WorkerArch

__all__ = [
    "DockerError",
    "build_wheels_in_container",
    "run",
    "run_tests",
]

# Docker CLI exit codes indicating daemon, image, or command launch failure.
_DOCKER_FAILURE_EXIT_CODES = frozenset({125, 126, 127})
_SIGNAL_EXIT_BASE = 128
_MANIFEST_NAME = "manifest.json"
_STATUS_NAME = "status.json"

# --- Container mount constants ---

_WORKSPACE_MOUNT = "/home/hadoop/workspace"
_PIP_WORK_MOUNT = "/tmp/gtk-pip-work"  # noqa: S108  # nosec B108
_STAGED_SRC_PREFIX = "/tmp/gtk-src"  # noqa: S108  # nosec B108
_GLUEWHEELS_STAGING_MOUNT = "/tmp/gtk-staging"  # noqa: S108  # nosec B108
_PYTHON_TARGET_MOUNT = "/tmp/gtk-python"  # noqa: S108  # nosec B108
_CONTAINER_SCRIPT_MOUNT = "/tmp/gtk-container.py"  # noqa: S108  # nosec B108
_PYTEST_CACHE_DIR = "/tmp/gtk-pytest-cache"  # noqa: S108  # nosec B108


# --- Exceptions & internal data ---


class DockerError(Exception):
    """Docker is unavailable or the container failed to launch."""


@dataclass(frozen=True, slots=True)
class _VolumeMount:
    """One host-to-container bind mount."""

    host_path: Path
    container_path: str
    read_only: bool = False

    def to_flag(self) -> str:
        """Render the Docker ``-v`` mount argument."""
        suffix = ":ro" if self.read_only else ""
        return f"{self.host_path.resolve()}:{self.container_path}{suffix}"


@dataclass(frozen=True, slots=True)
class _ContainerSpec:
    """Declarative request for one ``container.py entry`` run."""

    mode: Literal["run", "test", "wheels"]
    platform: str | None
    include_pip: bool
    capture: bool
    extra_mounts: Sequence[_VolumeMount] = ()
    wheels_dir: str | None = None
    pythonpath: Sequence[str] = ()
    exec_cmd: Sequence[str] = ()


# --- Pure helpers ---


def _workspace_relative(
    project_dir: Path,
    path: Path,
    *,
    label: str,
) -> str:
    """Return ``path`` relative to ``project_dir`` for container mounts."""
    resolved_root = project_dir.resolve()
    resolved_path = path.resolve()
    try:
        return resolved_path.relative_to(resolved_root).as_posix()
    except ValueError as err:
        msg = (
            f"{label} must be inside project directory {resolved_root} "
            f"for container mounting: {path}"
        )
        raise JobConfigError(msg) from err


def _workspace_path(project_dir: Path, path: Path, *, label: str) -> str:
    """Return the container path for ``path`` under ``_WORKSPACE_MOUNT``."""
    relative = _workspace_relative(project_dir, path, label=label)
    if relative == ".":
        return _WORKSPACE_MOUNT
    return f"{_WORKSPACE_MOUNT}/{relative}"


def _build_docker_run_argv(
    job: GlueJobProject,
    *,
    platform: str | None,
    mounts: Sequence[_VolumeMount],
) -> list[str]:
    """Build ``docker run`` argv invoking ``container.py entry``."""
    workspace = _VolumeMount(job.project_dir, f"{_WORKSPACE_MOUNT}/")
    platform_flags = ("--platform", platform) if platform is not None else ()
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        *platform_flags,
        "-v",
        workspace.to_flag(),
        *[flag for mount in mounts for flag in ("-v", mount.to_flag())],
        "--workdir",
        _WORKSPACE_MOUNT,
        "--entrypoint",
        "python3",
        job.runtime.docker_image,
        _CONTAINER_SCRIPT_MOUNT,
        "entry",
        _PIP_WORK_MOUNT,
    ]


def _build_manifest(spec: _ContainerSpec, staged: StagedWorkspace) -> str:
    """Serialize ``manifest.json`` describing container execution."""
    has_pip = spec.include_pip
    data: dict[str, object] = {
        "mode": spec.mode,
        "deps_tar": (
            f"{_PIP_WORK_MOUNT}/{DEPS_TAR_NAME}"
            if staged.has_deps_tar
            else None
        ),
        "staged_src_dir": _STAGED_SRC_PREFIX,
        "pip_conf": f"{_PIP_WORK_MOUNT}/{PIP_CONF_NAME}" if has_pip else None,
        "requirements": (
            f"{_PIP_WORK_MOUNT}/requirements.in" if has_pip else None
        ),
        "constraints": (
            f"{_PIP_WORK_MOUNT}/constraints.txt" if has_pip else None
        ),
        "python_target_dir": _PYTHON_TARGET_MOUNT,
        "wheels_dir": spec.wheels_dir,
        "pythonpath": list(spec.pythonpath),
        "exec": list(spec.exec_cmd),
    }
    return dumps(data)


# --- Workspace, execution & exit handling ---


@contextmanager
def _open_work_dir(
    job: GlueJobProject,
    *,
    include_pip: bool,
) -> Generator[StagedWorkspace, None, None]:
    """Open a full pip workspace bundle or a bare temp dir for manifest."""
    if not include_pip:
        with private_temp_dir(container_writable=True) as work:
            yield StagedWorkspace(path=work, has_deps_tar=False)
        return
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    with container_pip_workspace(
        job.dependencies,
        job.project_dir,
        policy.constraint_pins,
        work_mount=_PIP_WORK_MOUNT,
        staged_src_prefix=_STAGED_SRC_PREFIX,
    ) as staged:
        yield staged


def _invoke_docker(
    argv: Sequence[str],
    *,
    capture: bool,
) -> CompletedProcess[str]:
    """Run ``docker`` with list argv, raising :exc:`DockerError` on exec."""
    if which("docker") is None:
        msg = "docker not found in PATH"
        raise DockerError(msg)
    try:
        return subprocess_run(  # noqa: S603
            argv,
            check=False,
            capture_output=capture,
            text=capture,
            shell=False,
        )  # nosec B603
    except OSError as err:
        raise DockerError(str(err)) from err


def _read_status_phase(work_dir: Path) -> str | None:
    """Return the phase recorded in ``status.json``, or ``None`` if absent."""
    status_path = work_dir / _STATUS_NAME
    if not status_path.is_file():
        return None
    data: object = loads(status_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    phase = cast("dict[str, object]", data).get("phase")
    return phase if isinstance(phase, str) else None


def _raise_setup_error(
    rc: int,
    result: CompletedProcess[str],
    *,
    capture: bool,
) -> NoReturn:
    """Raise :exc:`PipError` for a failed container setup phase."""
    if capture:
        raise pip_error_from_returncode(
            rc,
            stdout=result.stdout,
            stderr=result.stderr,
        )
    msg = "dependency installation failed in container"
    raise PipError(msg, returncode=rc)


def _check_exit(
    result: CompletedProcess[str],
    work_dir: Path,
    *,
    capture: bool,
) -> int:
    """Translate Docker launch and container setup failures uniformly."""
    rc = result.returncode
    if rc == 0 or (not capture and rc >= _SIGNAL_EXIT_BASE):
        return rc
    phase = _read_status_phase(work_dir)
    if phase == "setup":
        _raise_setup_error(rc, result, capture=capture)
    if phase == "target":
        return rc
    if rc in _DOCKER_FAILURE_EXIT_CODES:
        detail = (
            (result.stderr or "").strip()
            or (result.stdout or "").strip()
            or f"docker exited with status {rc}"
        )
        raise DockerError(detail)
    if capture:
        raise pip_error_from_returncode(
            rc,
            stdout=result.stdout,
            stderr=result.stderr,
        )
    return rc


def _run_in_container(job: GlueJobProject, spec: _ContainerSpec) -> int:
    """Stage workspace + manifest, run ``container.py``, check exit code."""
    script_res = files("aws_glue_toolkit").joinpath("container.py")
    with (
        _open_work_dir(job, include_pip=spec.include_pip) as staged,
        as_file(script_res) as script_host,
    ):
        manifest = _build_manifest(spec, staged)
        _ = (staged.path / _MANIFEST_NAME).write_text(
            manifest,
            encoding="utf-8",
        )
        mounts = [
            *spec.extra_mounts,
            _VolumeMount(staged.path, _PIP_WORK_MOUNT),
            _VolumeMount(
                Path(script_host),
                _CONTAINER_SCRIPT_MOUNT,
                read_only=True,
            ),
        ]
        argv = _build_docker_run_argv(
            job,
            platform=spec.platform,
            mounts=mounts,
        )
        result = _invoke_docker(argv, capture=spec.capture)
        return _check_exit(result, staged.path, capture=spec.capture)


# --- Public entry points ---


def build_wheels_in_container(
    job: GlueJobProject,
    wheels_dir: Path,
    *,
    target_arch: WorkerArch,
) -> None:
    """Build wheels inside the target-arch Glue Docker image.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        wheels_dir: Staging ``wheels/`` directory inside a container-writable
            parent mounted into the container at ``/tmp/gtk-staging``.
        target_arch: Validated target Glue worker CPU architecture.

    Raises:
        DockerError: Docker CLI/daemon failure (including exit
            ``125``/``126``/``127`` when ``status.json`` is absent).
        PipError: Host pip config invalid or non-zero exit from ``pip wheel``.
        DependencySpecError: A dependency spec could not be prepared.

    """
    spec = _ContainerSpec(
        mode="wheels",
        platform=DOCKER_PLATFORM[target_arch],
        include_pip=True,
        capture=True,
        extra_mounts=[
            _VolumeMount(wheels_dir.parent, _GLUEWHEELS_STAGING_MOUNT),
        ],
        wheels_dir=f"{_GLUEWHEELS_STAGING_MOUNT}/wheels",
    )
    _ = _run_in_container(job, spec)


def run(
    job: GlueJobProject,
    *job_args: str,
    worker_arch: WorkerArch | None = None,
) -> int:
    """Run the Glue job in the official AWS Glue local Docker image.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        *job_args: Extra CLI tokens forwarded to the job script.
        worker_arch: Validated Glue worker CPU architecture, or ``None`` to
            omit ``--platform`` (uses host native, or the cached local tag on
            classic Docker image stores).

    Returns:
        Exit code returned by the container process (including signals
        ``>= 128``).

    Raises:
        JobConfigError: Configured ``script`` escapes ``project_dir``.
        DockerError: Docker unavailable, launch failed, or exit
            ``125``/``126``/``127`` when ``status.json`` is absent.
        PipError: Host pip config invalid or container dependency setup failed.
        DependencySpecError: A dependency spec could not be prepared.

    """
    docker_platform = (
        None if worker_arch is None else DOCKER_PLATFORM[worker_arch]
    )
    script_path = _workspace_path(job.project_dir, job.script, label="script")
    has_job_name = any(
        token == "--JOB_NAME"  # noqa: S105  # nosec B105
        or token.startswith("--JOB_NAME=")
        for token in job_args
    )
    args = (
        list(job_args) if has_job_name else ["--JOB_NAME", job.name, *job_args]
    )
    exec_cmd = ["spark-submit", _CONTAINER_SCRIPT_MOUNT, "spark", script_path]
    exec_cmd.extend(args)
    spec = _ContainerSpec(
        mode="run",
        platform=docker_platform,
        include_pip=bool(job.dependencies),
        capture=False,
        pythonpath=[_PYTHON_TARGET_MOUNT] if job.dependencies else [],
        exec_cmd=exec_cmd,
    )
    return _run_in_container(job, spec)


def run_tests(
    job: GlueJobProject,
    *pytest_args: str,
    worker_arch: WorkerArch | None = None,
) -> int:
    """Run pytest in the official AWS Glue local Docker image.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        *pytest_args: Extra CLI tokens forwarded to ``pytest``.
        worker_arch: Validated Glue worker CPU architecture, or ``None`` to
            omit ``--platform`` (uses host native, or the cached local tag on
            classic Docker image stores).

    Returns:
        Exit code returned by the container process (including signals
        ``>= 128``).

    Raises:
        JobConfigError: Configured ``tests`` directory does not exist, or
            ``source`` / ``tests`` escapes ``project_dir``.
        DockerError: Docker unavailable, launch failed, or exit
            ``125``/``126``/``127`` when ``status.json`` is absent.
        PipError: Host pip config invalid or container dependency setup failed.
        DependencySpecError: A dependency spec could not be prepared.

    """
    docker_platform = (
        None if worker_arch is None else DOCKER_PLATFORM[worker_arch]
    )
    if not job.tests_dir.is_dir():
        msg = f"tests directory not found: {job.tests_dir}"
        raise JobConfigError(msg)
    source_mount = _workspace_path(
        job.project_dir,
        job.source_dir,
        label="source",
    )
    tests_rel = _workspace_relative(
        job.project_dir,
        job.tests_dir,
        label="tests",
    )
    targets = (
        list(pytest_args)
        if pytest_args and not pytest_args[0].startswith("-")
        else [tests_rel, *pytest_args]
    )
    pythonpath = (
        [_PYTHON_TARGET_MOUNT, source_mount]
        if job.dependencies
        else [source_mount]
    )
    spec = _ContainerSpec(
        mode="test",
        platform=docker_platform,
        include_pip=bool(job.dependencies),
        capture=False,
        pythonpath=pythonpath,
        exec_cmd=[
            "python3",
            "-m",
            "pytest",
            "-o",
            f"cache_dir={_PYTEST_CACHE_DIR}",
            *targets,
        ],
    )
    return _run_in_container(job, spec)
