"""Docker container mounts, argv builders, pip.conf snapshot, and runners.

Single owner of all AWS Glue container mount constants, container ``file:``
URL rewriting, ``build_wheels_in_container``, ``run``, and ``run_tests``.

Note:
    ``# nosec B404`` — reviewed ``subprocess.run(..., shell=False)`` import
    used with list argv in :func:`_run_container` and
    :func:`_capture_container_output`.

"""

from __future__ import annotations

from configparser import ConfigParser
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import as_file, files
from io import StringIO
from pathlib import Path
from shlex import join as shlex_join, quote as shlex_quote
from shutil import which
from subprocess import run as subprocess_run  # nosec B404
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal

from pip._internal.configuration import OVERRIDE_ORDER, Configuration
from pip._internal.exceptions import (
    ConfigurationError,
    ConfigurationFileCouldNotBeLoaded,
)

from aws_glue_toolkit.dependencies import (
    glue_image_pin_policy,
    pip_error_from_returncode,
    pip_workspace,
    resolve_file_dependency,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from subprocess import CompletedProcess  # nosec B404

    from aws_glue_toolkit.config import GlueJobProject

__all__ = [
    "DockerError",
    "build_wheels_in_container",
    "run",
    "run_tests",
]

# Docker CLI exit codes indicating daemon, image, or command launch failure.
_DOCKER_FAILURE_EXIT_CODES = frozenset({125, 126, 127})

# --- Container mount constants ---

WORKSPACE_MOUNT = "/home/hadoop/workspace"
EXTERNAL_MOUNT_PREFIX = "/tmp/gtk-ext"  # noqa: S108  # nosec B108
PIP_WORK_MOUNT = "/tmp/gtk-pip-work"  # noqa: S108  # nosec B108
PIP_CONFIG_MOUNT = "/tmp/gtk-pip.conf"  # noqa: S108  # nosec B108
GLUEWHEELS_STAGING_MOUNT = "/tmp/gtk-staging"  # noqa: S108  # nosec B108
PYTHON_TARGET_MOUNT = "/tmp/gtk-python"  # noqa: S108  # nosec B108
SHIM_MOUNT = "/tmp/gtk-shim.py"  # noqa: S108  # nosec B108

# Host-local / path-bound options omitted from the container pip.conf.
_PIP_CONFIG_SKIP_KEYS = frozenset(
    {
        "cache-dir",
        "cert",
        "client-cert",
        "log",
        "prefix",
        "python",
        "root",
        "src",
        "target",
    },
)


# --- Exceptions & internal data ---


class DockerError(Exception):
    """Docker is unavailable or the container failed to launch."""


@dataclass(frozen=True, slots=True)
class _PreparedRequirements:
    """Dependency specs rewritten for container pip and extra bind mounts."""

    rewritten_specs: tuple[str, ...]
    extra_mounts: tuple[tuple[Path, str], ...]


# --- Pure path & container requirement rewriting ---


def _workspace_path(project_dir: Path, path: Path) -> str:
    """Return the container path for ``path`` under ``WORKSPACE_MOUNT``."""
    return f"{WORKSPACE_MOUNT}/{path.relative_to(project_dir).as_posix()}"


def _mount_root_and_target(resolved_path: Path) -> tuple[Path, Path]:
    """Return ``(mount_root, target_path)`` for a resolved dependency path."""
    if resolved_path.is_file():
        return resolved_path.parent, resolved_path
    return resolved_path, resolved_path


def _container_file_url(
    host_path: Path,
    project_dir: Path,
    mount_by_host: dict[Path, str],
) -> str:
    """Build a container ``file://`` URL for a resolved ``host_path``."""
    if host_path.is_relative_to(project_dir):
        relative = host_path.relative_to(project_dir).as_posix()
        return f"file://{WORKSPACE_MOUNT}/{relative}"

    mount_root, target = _mount_root_and_target(host_path)
    container_path = mount_by_host[mount_root]
    suffix = target.relative_to(mount_root).as_posix()
    if suffix == ".":
        return f"file://{container_path}"
    return f"file://{container_path}/{suffix}"


def _build_external_mounts(
    file_dependencies: Sequence[tuple[str, Path, str]],
    project_dir: Path,
) -> dict[Path, str]:
    """Assign deterministic mount indices sorted by host directory path."""
    roots = sorted(
        {
            _mount_root_and_target(host_path)[0]
            for _, host_path, _ in file_dependencies
            if not host_path.is_relative_to(project_dir)
        },
        key=str,
    )
    return {
        root: f"{EXTERNAL_MOUNT_PREFIX}/{index}"
        for index, root in enumerate(roots)
    }


def _rewrite_container_dependency(
    spec: str,
    item: tuple[str, Path, str] | None,
    project_dir: Path,
    mount_by_host: dict[Path, str],
) -> str | None:
    """Rewrite one dependency for container pip, or skip if blank."""
    if item is not None:
        stripped, host_path, file_url = item
        url = _container_file_url(host_path, project_dir, mount_by_host)
        return stripped.replace(file_url, url, 1)
    return spec.strip() or None


def _rewrite_dependencies_for_container(
    specs: Sequence[str],
    project_dir: Path,
) -> _PreparedRequirements:
    """Validate dependencies and rewrite ``file:`` URLs for container pip."""
    resolved_project = project_dir.resolve()
    parsed = [
        resolve_file_dependency(spec, resolved_project) for spec in specs
    ]
    file_dependencies = [item for item in parsed if item is not None]
    mount_by_host = _build_external_mounts(file_dependencies, resolved_project)
    rewritten = tuple(
        rewritten_spec
        for spec, item in zip(specs, parsed, strict=True)
        if (
            rewritten_spec := _rewrite_container_dependency(
                spec,
                item,
                resolved_project,
                mount_by_host,
            )
        )
        is not None
    )
    return _PreparedRequirements(
        rewritten_specs=rewritten,
        extra_mounts=tuple(mount_by_host.items()),
    )


# --- Pure argv builders ---


def _pip_install_command() -> str:
    """Shell command that installs staged deps into ``PYTHON_TARGET_MOUNT``."""
    args = [
        "install",
        "--target",
        PYTHON_TARGET_MOUNT,
        "--requirement",
        f"{PIP_WORK_MOUNT}/requirements.in",
        "--constraint",
        f"{PIP_WORK_MOUNT}/constraints.txt",
        "--quiet",
    ]
    return f"python3 -m pip {shlex_join(args)}"


def _pytest_targets(
    project_dir: Path,
    tests_dir: Path,
    pytest_args: Sequence[str],
) -> Sequence[str]:
    """Return pytest path/option tokens for the container command."""
    if pytest_args and not pytest_args[0].startswith("-"):
        return pytest_args
    return [tests_dir.relative_to(project_dir).as_posix(), *pytest_args]


def _build_spark_argv(
    job: GlueJobProject,
    job_args: Sequence[str],
    *,
    install_deps: bool = False,
) -> list[str]:
    """Build ``spark-submit`` argv (optionally preceded by pip install)."""
    script_path = _workspace_path(job.project_dir, job.script)
    has_job_name = any(
        token == "--JOB_NAME"  # noqa: S105  # nosec B105
        or token.startswith("--JOB_NAME=")
        for token in job_args
    )
    args = (
        list(job_args) if has_job_name else ["--JOB_NAME", job.name, *job_args]
    )
    submit = ["spark-submit", SHIM_MOUNT, script_path, *args]
    if not install_deps:
        return submit
    command = (
        f"{_pip_install_command()} && "
        f"export PYTHONPATH={shlex_quote(PYTHON_TARGET_MOUNT)}:$PYTHONPATH && "
        f"{shlex_join(submit)}"
    )
    return ["-c", command]


def _build_pytest_argv(
    job: GlueJobProject,
    pytest_args: Sequence[str],
    *,
    install_deps: bool = False,
) -> list[str]:
    """Build ``-c`` tokens to run ``pytest`` (failing fast on pip error)."""
    source_mount = _workspace_path(job.project_dir, job.source_dir)
    targets = _pytest_targets(job.project_dir, job.tests_dir, pytest_args)
    if not install_deps:
        command = (
            f"export PYTHONPATH={shlex_quote(source_mount)}:$PYTHONPATH; "
            f"python3 -m pytest {shlex_join(targets)}"
        )
        return ["-c", command]
    command = (
        f"{_pip_install_command()} && "
        f"export PYTHONPATH={shlex_quote(PYTHON_TARGET_MOUNT)}:"
        f"{shlex_quote(source_mount)}:$PYTHONPATH && "
        f"python3 -m pytest {shlex_join(targets)}"
    )
    return ["-c", command]


def _build_docker_run_argv(
    job: GlueJobProject,
    container_command: Sequence[str],
    *,
    platform: str | None = None,
    extra_volumes: Sequence[tuple[Path, str]] = (),
    env_forwards: Sequence[str] = (),
) -> list[str]:
    """Build a ``docker run`` argv list for one Glue local container."""
    host_dir = job.project_dir.resolve()
    platform_flags = ("--platform", platform) if platform is not None else ()
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        *platform_flags,
        *[flag for var in env_forwards for flag in ("-e", var)],
        "-v",
        f"{host_dir}:{WORKSPACE_MOUNT}/",
        *[
            flag
            for host_path, container_path in extra_volumes
            for flag in ("-v", f"{host_path.resolve()}:{container_path}")
        ],
        "--workdir",
        WORKSPACE_MOUNT,
        job.runtime.docker_image,
        *container_command,
    ]


# --- Host pip config snapshot ---


def _pip_config_section_and_option(key: str) -> tuple[str, str] | None:
    """Map a pip configuration key to ``(section, option)``, or skip."""
    normalized = key.replace(":env:.", "global.", 1)
    section, _, option = normalized.partition(".")
    if not option or option in _PIP_CONFIG_SKIP_KEYS:
        return None
    return section, option


def _load_host_pip_settings() -> dict[str, object]:
    """Load flat host pip settings merged in pip override order."""
    configuration = Configuration(isolated=False)
    try:
        configuration.load()
    except (ConfigurationFileCouldNotBeLoaded, ConfigurationError) as err:
        raise DockerError(str(err)) from err
    return {
        key: value
        for variant in OVERRIDE_ORDER
        for bucket in configuration.get_values_in_config(variant).values()
        for key, value in bucket.items()
    }


def _serialize_pip_config(sections: dict[str, dict[str, str]]) -> str:
    """Serialize nested pip config sections to INI text."""
    if not sections:
        return ""
    parser = ConfigParser(interpolation=None)
    parser.read_dict(sections)
    buffer = StringIO()
    parser.write(buffer, space_around_delimiters=True)
    return buffer.getvalue()


def _build_pip_config_ini(settings: dict[str, object]) -> str:
    """Filter flat host pip settings and return ``pip.conf`` INI text."""
    sections: dict[str, dict[str, str]] = {}
    for key, value in settings.items():
        parsed = _pip_config_section_and_option(key)
        if parsed is None:
            continue
        section, option = parsed
        sections.setdefault(section, {})[option] = str(value)
    return _serialize_pip_config(sections)


@contextmanager
def _mounted_host_pip_config() -> Generator[
    tuple[tuple[Path, str], tuple[str, ...]],
    None,
    None,
]:
    """Yield a mounted host ``pip.conf`` and ``PIP_CONFIG_FILE`` env token."""
    ini = _build_pip_config_ini(_load_host_pip_settings())
    with TemporaryDirectory() as tmp:
        config_path = Path(tmp) / "pip.conf"
        _ = config_path.write_text(ini, encoding="utf-8")
        yield (
            (config_path, PIP_CONFIG_MOUNT),
            (f"PIP_CONFIG_FILE={PIP_CONFIG_MOUNT}",),
        )


# --- Subprocess shells ---


def _ensure_docker_available() -> None:
    """Raise :exc:`DockerError` when ``docker`` is not on ``PATH``."""
    if which("docker") is None:
        msg = "docker not found in PATH"
        raise DockerError(msg)


def _run_container(argv: Sequence[str]) -> int:
    """Run ``docker`` and pass stdout/stderr through unchanged."""
    _ensure_docker_available()
    try:
        return subprocess_run(  # noqa: S603
            argv,
            check=False,
            shell=False,
        ).returncode  # nosec B603
    except OSError as err:
        raise DockerError(str(err)) from err


def _capture_container_output(argv: Sequence[str]) -> CompletedProcess[str]:
    """Run ``docker`` and capture stdout and stderr."""
    _ensure_docker_available()
    try:
        return subprocess_run(  # noqa: S603
            argv,
            check=False,
            capture_output=True,
            text=True,
            shell=False,
        )  # nosec B603
    except OSError as err:
        raise DockerError(str(err)) from err


# --- High-level container entry points ---


@contextmanager
def _staged_container_argv(
    job: GlueJobProject,
    container_command: Sequence[str],
    *,
    platform: str | None,
    extra_volumes: Sequence[tuple[Path, str]] = (),
) -> Generator[list[str], None, None]:
    """Yield ``docker run`` argv with staged pip workspace and config."""
    policy = glue_image_pin_policy(job.runtime, job.dependencies)
    prepared = _rewrite_dependencies_for_container(
        job.dependencies,
        job.project_dir,
    )
    with (
        pip_workspace(
            prepared.rewritten_specs,
            policy.constraint_pins,
            container_writable=True,
        ) as work,
        _mounted_host_pip_config() as (pip_config_mount, env_forwards),
    ):
        yield _build_docker_run_argv(
            job,
            container_command,
            platform=platform,
            extra_volumes=[
                *extra_volumes,
                (work, PIP_WORK_MOUNT),
                *prepared.extra_mounts,
                pip_config_mount,
            ],
            env_forwards=env_forwards,
        )


def _raise_if_container_failed(result: CompletedProcess[str]) -> None:
    """Raise ``DockerError`` for Docker failures or ``PipError`` for pip."""
    if result.returncode == 0:
        return
    if result.returncode in _DOCKER_FAILURE_EXIT_CODES:
        detail = (
            (result.stderr or "").strip()
            or (result.stdout or "").strip()
            or f"docker exited with status {result.returncode}"
        )
        raise DockerError(detail)
    raise pip_error_from_returncode(
        result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
    )


def build_wheels_in_container(job: GlueJobProject, wheels_dir: Path) -> None:
    """Build wheels inside the worker-arch Glue Docker image.

    Args:
        job: Resolved job configuration from ``load_pyproject``.
        wheels_dir: Staging ``wheels/`` directory inside a container-writable
            parent mounted at ``GLUEWHEELS_STAGING_MOUNT``.

    Raises:
        DockerError: Docker CLI/daemon failure (including exit
            ``125``/``126``/``127``).
        PipError: Non-Docker non-zero exit from ``pip wheel``.
        RequirementPreparationError: A dependency spec could not be prepared.

    """
    pip_args = [
        "wheel",
        "--requirement",
        f"{PIP_WORK_MOUNT}/requirements.in",
        "--constraint",
        f"{PIP_WORK_MOUNT}/constraints.txt",
        "--wheel-dir",
        f"{GLUEWHEELS_STAGING_MOUNT}/wheels",
        "--no-cache-dir",
    ]
    with _staged_container_argv(
        job,
        ["-c", f"python3 -m pip {shlex_join(pip_args)}"],
        platform=job.runtime.worker_docker_platform,
        extra_volumes=[(wheels_dir.parent, GLUEWHEELS_STAGING_MOUNT)],
    ) as argv:
        result = _capture_container_output(argv)
    _raise_if_container_failed(result)


def _launch_glue_command(
    job: GlueJobProject,
    container_command: Sequence[str],
    *,
    platform: str | None,
    extra_volumes: Sequence[tuple[Path, str]] = (),
) -> int:
    """Launch one Glue container, staging deps only when present."""
    if not job.dependencies:
        return _run_container(
            _build_docker_run_argv(
                job,
                container_command,
                platform=platform,
                extra_volumes=extra_volumes,
            ),
        )
    with _staged_container_argv(
        job,
        container_command,
        platform=platform,
        extra_volumes=extra_volumes,
    ) as argv:
        return _run_container(argv)


def run(
    job: GlueJobProject,
    *job_args: str,
    platform: Literal["native", "worker"] = "native",
) -> int:
    """Run the Glue job in the official AWS Glue local Docker image."""
    docker_platform = (
        None if platform == "native" else job.runtime.worker_docker_platform
    )
    command = _build_spark_argv(
        job,
        job_args,
        install_deps=bool(job.dependencies),
    )
    shim = files("aws_glue_toolkit").joinpath("shim.py")
    with as_file(shim) as shim_host:
        return _launch_glue_command(
            job,
            command,
            platform=docker_platform,
            extra_volumes=[(Path(shim_host), SHIM_MOUNT)],
        )


def run_tests(
    job: GlueJobProject,
    *pytest_args: str,
    platform: Literal["native", "worker"] = "native",
) -> int:
    """Run pytest in the official AWS Glue local Docker image."""
    if not job.tests_dir.is_dir():
        msg = f"tests directory not found: {job.tests_dir}"
        raise ValueError(msg)
    docker_platform = (
        None if platform == "native" else job.runtime.worker_docker_platform
    )
    command = _build_pytest_argv(
        job,
        pytest_args,
        install_deps=bool(job.dependencies),
    )
    return _launch_glue_command(job, command, platform=docker_platform)
