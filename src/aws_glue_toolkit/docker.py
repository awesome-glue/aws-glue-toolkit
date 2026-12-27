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
from typing import TYPE_CHECKING, Literal, cast

from aws_glue_toolkit.config import docker_platform_for, resolve_worker_arch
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
    container_temp_dir,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from subprocess import CompletedProcess  # nosec B404

    from aws_glue_toolkit.config import (
        GlueJobProject,
        GlueRuntimeMetadata,
        WorkerArch,
    )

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

WORKSPACE_MOUNT = "/home/hadoop/workspace"
PIP_WORK_MOUNT = "/tmp/gtk-pip-work"  # noqa: S108  # nosec B108
STAGED_SRC_PREFIX = "/tmp/gtk-src"  # noqa: S108  # nosec B108
GLUEWHEELS_STAGING_MOUNT = "/tmp/gtk-staging"  # noqa: S108  # nosec B108
PYTHON_TARGET_MOUNT = "/tmp/gtk-python"  # noqa: S108  # nosec B108
CONTAINER_SCRIPT_MOUNT = "/tmp/gtk-container.py"  # noqa: S108  # nosec B108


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


def _workspace_path(project_dir: Path, path: Path) -> str:
    """Return the container path for ``path`` under ``WORKSPACE_MOUNT``."""
    relative = path.relative_to(project_dir).as_posix()
    if relative == ".":
        return WORKSPACE_MOUNT
    return f"{WORKSPACE_MOUNT}/{relative}"


def _build_docker_run_argv(
    job: GlueJobProject,
    *,
    platform: str | None,
    mounts: Sequence[_VolumeMount],
) -> list[str]:
    """Build ``docker run`` argv invoking ``container.py entry``."""
    workspace = _VolumeMount(job.project_dir, f"{WORKSPACE_MOUNT}/")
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
        WORKSPACE_MOUNT,
        "--entrypoint",
        "python3",
        job.runtime.docker_image,
        CONTAINER_SCRIPT_MOUNT,
        "entry",
        PIP_WORK_MOUNT,
    ]


def _build_manifest(spec: _ContainerSpec, staged: StagedWorkspace) -> str:
    """Serialize ``manifest.json`` describing container execution."""
    has_pip = spec.include_pip
    data: dict[str, object] = {
        "mode": spec.mode,
        "deps_tar": (
            f"{PIP_WORK_MOUNT}/{DEPS_TAR_NAME}"
            if staged.has_deps_tar
            else None
        ),
        "staged_src_dir": STAGED_SRC_PREFIX,
        "pip_conf": f"{PIP_WORK_MOUNT}/{PIP_CONF_NAME}" if has_pip else None,
        "requirements": (
            f"{PIP_WORK_MOUNT}/requirements.in" if has_pip else None
        ),
        "constraints": (
            f"{PIP_WORK_MOUNT}/constraints.txt" if has_pip else None
        ),
        "python_target_dir": PYTHON_TARGET_MOUNT,
        "wheels_dir": spec.wheels_dir,
        "pythonpath": list(spec.pythonpath),
        "exec": list(spec.exec_cmd),
    }
    return dumps(data)


# --- Workspace & subprocess execution ---


@contextmanager
def _open_work_dir(
    job: GlueJobProject,
    *,
    include_pip: bool,
) -> Generator[StagedWorkspace, None, None]:
    """Open a full pip workspace bundle or a bare temp dir for manifest."""
    if not include_pip:
        with container_temp_dir(container_writable=True) as work:
            yield StagedWorkspace(path=work, has_deps_tar=False)
        return
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    with container_pip_workspace(
        job.dependencies,
        job.project_dir,
        policy.constraint_pins,
        work_mount=PIP_WORK_MOUNT,
        staged_src_prefix=STAGED_SRC_PREFIX,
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


def _is_setup_failure(work_dir: Path) -> bool:
    """Return ``True`` when ``container.py`` recorded a setup failure."""
    status_path = work_dir / _STATUS_NAME
    if not status_path.is_file():
        return False
    data: object = loads(status_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False
    return cast("dict[str, object]", data).get("phase") == "setup"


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
    if rc in _DOCKER_FAILURE_EXIT_CODES:
        detail = (
            (result.stderr or "").strip()
            or (result.stdout or "").strip()
            or f"docker exited with status {rc}"
        )
        raise DockerError(detail)
    if capture or _is_setup_failure(work_dir):
        if capture:
            raise pip_error_from_returncode(
                rc,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        msg = "dependency installation failed in container"
        raise PipError(msg, returncode=rc)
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
            _VolumeMount(staged.path, PIP_WORK_MOUNT),
            _VolumeMount(
                Path(script_host),
                CONTAINER_SCRIPT_MOUNT,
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


def _resolve_docker_platform(
    runtime: GlueRuntimeMetadata,
    worker_arch: WorkerArch | None,
) -> str | None:
    """Resolve optional ``worker_arch`` to a Docker ``--platform`` value."""
    if worker_arch is None:
        return None
    return docker_platform_for(resolve_worker_arch(runtime, worker_arch))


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
            parent mounted at ``GLUEWHEELS_STAGING_MOUNT``.
        target_arch: Target Glue worker CPU architecture.

    Raises:
        UnsupportedWorkerArchError: ``target_arch`` is not supported by
            ``job.runtime``.
        DockerError: Docker CLI/daemon failure (including exit
            ``125``/``126``/``127``).
        PipError: Host pip config invalid or non-zero exit from ``pip wheel``.
        RequirementPreparationError: A dependency spec could not be prepared.

    """
    resolved = resolve_worker_arch(job.runtime, target_arch)
    spec = _ContainerSpec(
        mode="wheels",
        platform=docker_platform_for(resolved),
        include_pip=True,
        capture=True,
        extra_mounts=[
            _VolumeMount(wheels_dir.parent, GLUEWHEELS_STAGING_MOUNT),
        ],
        wheels_dir=f"{GLUEWHEELS_STAGING_MOUNT}/wheels",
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
        worker_arch: Glue worker CPU architecture, or ``None`` for host native.

    Returns:
        Exit code returned by the container process (including signals
        ``>= 128``).

    Raises:
        UnsupportedWorkerArchError: ``worker_arch`` is not supported by
            ``job.runtime``.
        DockerError: Docker unavailable, launch failed, or exit
            ``125``/``126``/``127``.
        PipError: Host pip config invalid or container dependency setup failed.
        RequirementPreparationError: A dependency spec could not be prepared.

    """
    docker_platform = _resolve_docker_platform(job.runtime, worker_arch)
    script_path = _workspace_path(job.project_dir, job.script)
    has_job_name = any(
        token == "--JOB_NAME"  # noqa: S105  # nosec B105
        or token.startswith("--JOB_NAME=")
        for token in job_args
    )
    args = (
        list(job_args) if has_job_name else ["--JOB_NAME", job.name, *job_args]
    )
    exec_cmd = ["spark-submit", CONTAINER_SCRIPT_MOUNT, "spark", script_path]
    exec_cmd.extend(args)
    spec = _ContainerSpec(
        mode="run",
        platform=docker_platform,
        include_pip=bool(job.dependencies),
        capture=False,
        pythonpath=[PYTHON_TARGET_MOUNT] if job.dependencies else [],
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
        worker_arch: Glue worker CPU architecture, or ``None`` for host native.

    Returns:
        Exit code returned by the container process (including signals
        ``>= 128``).

    Raises:
        UnsupportedWorkerArchError: ``worker_arch`` is not supported by
            ``job.runtime``.
        ValueError: Configured ``tests`` directory does not exist.
        DockerError: Docker unavailable, launch failed, or exit
            ``125``/``126``/``127``.
        PipError: Host pip config invalid or container dependency setup failed.
        RequirementPreparationError: A dependency spec could not be prepared.

    """
    docker_platform = _resolve_docker_platform(job.runtime, worker_arch)
    if not job.tests_dir.is_dir():
        msg = f"tests directory not found: {job.tests_dir}"
        raise ValueError(msg)
    source_mount = _workspace_path(job.project_dir, job.source_dir)
    targets = (
        list(pytest_args)
        if pytest_args and not pytest_args[0].startswith("-")
        else [
            job.tests_dir.relative_to(job.project_dir).as_posix(),
            *pytest_args,
        ]
    )
    pythonpath = (
        [PYTHON_TARGET_MOUNT, source_mount]
        if job.dependencies
        else [source_mount]
    )
    spec = _ContainerSpec(
        mode="test",
        platform=docker_platform,
        include_pip=bool(job.dependencies),
        capture=False,
        pythonpath=pythonpath,
        exec_cmd=["python3", "-m", "pytest", *targets],
    )
    return _run_in_container(job, spec)
