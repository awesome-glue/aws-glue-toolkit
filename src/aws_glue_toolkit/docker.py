"""Docker container mounts, argv builders, pip.conf snapshot, and runners.

Single owner of all AWS Glue container mount constants, container ``file:``
URL rewriting, ``build_wheels_in_container``, ``run``, and ``run_tests``.

Note:
    ``# nosec B404`` — reviewed ``subprocess.run(..., shell=False)`` import
    used with list argv in :func:`run_container` and
    :func:`run_container_capture`.

"""

from __future__ import annotations

from configparser import ConfigParser
from contextlib import contextmanager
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

from aws_glue_toolkit.deps import (
    PreparedRequirements,
    glue_image_pin_policy,
    pip_error_from_returncode,
    pip_workspace,
    resolve_file_dep,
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
EXT_MOUNT_PREFIX = "/tmp/gtk-ext"  # noqa: S108  # nosec B108
PIP_WORK_MOUNT = "/tmp/gtk-pip-work"  # noqa: S108  # nosec B108
PIP_CONFIG_MOUNT = "/tmp/gtk-pip.conf"  # noqa: S108  # nosec B108
GLUEWHEELS_STAGING_MOUNT = "/tmp/gtk-staging"  # noqa: S108  # nosec B108
PYTHON_TARGET_MOUNT = "/tmp/gtk-python"  # noqa: S108  # nosec B108
RUN_WRAPPER_MOUNT = "/tmp/gtk-run-wrapper.py"  # noqa: S108  # nosec B108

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


# --- Exceptions ---


class DockerError(Exception):
    """Docker is unavailable or the container failed to launch."""


# --- Pure path & container requirement rewriting ---


def project_path(project_dir: Path, path: Path) -> str:
    """Return the container path for ``path`` under ``WORKSPACE_MOUNT``."""
    return f"{WORKSPACE_MOUNT}/{path.relative_to(project_dir).as_posix()}"


def _mount_target(path: Path) -> tuple[Path, Path]:
    """Return ``(mount_root, target_path)`` for a ``file:`` dependency."""
    resolved = path.resolve()
    if resolved.is_file():
        return resolved.parent, resolved
    return resolved, resolved


def _container_file_url(
    host_path: Path,
    project_dir: Path,
    mount_by_host: dict[Path, str],
) -> str:
    """Build a container ``file://`` URL for ``host_path``."""
    if host_path.is_relative_to(project_dir):
        relative = host_path.relative_to(project_dir).as_posix()
        return f"file://{WORKSPACE_MOUNT}/{relative}"

    mount_root, target = _mount_target(host_path)
    container_path = mount_by_host[mount_root]
    suffix = target.relative_to(mount_root).as_posix()
    if suffix == ".":
        return f"file://{container_path}"
    return f"file://{container_path}/{suffix}"


def _build_ext_mounts(
    file_deps: Sequence[tuple[str, Path, str]],
    project_dir: Path,
) -> dict[Path, str]:
    """Assign deterministic mount indices sorted by host directory path."""
    roots = sorted(
        {
            _mount_target(host_path)[0]
            for _, host_path, _ in file_deps
            if not host_path.is_relative_to(project_dir)
        },
        key=str,
    )
    return {
        root: f"{EXT_MOUNT_PREFIX}/{idx}" for idx, root in enumerate(roots)
    }


def _rewrite_container_spec(
    spec: str,
    item: tuple[str, Path, str] | None,
    project_dir: Path,
    mount_by_host: dict[Path, str],
) -> str | None:
    """Rewrite one dependency spec for container pip, or skip if blank."""
    if item is not None:
        stripped, host_path, file_url = item
        url = _container_file_url(host_path, project_dir, mount_by_host)
        return stripped.replace(file_url, url, 1)
    return spec.strip() or None


def prepare_container_requirements(
    specs: Sequence[str],
    project_dir: Path,
) -> PreparedRequirements:
    """Validate specs and rewrite ``file:`` URLs for container pip."""
    resolved_project = project_dir.resolve()
    parsed = {
        idx: resolve_file_dep(spec, resolved_project)
        for idx, spec in enumerate(specs)
    }
    file_deps = [item for item in parsed.values() if item is not None]
    mount_by_host = _build_ext_mounts(file_deps, resolved_project)
    rewritten = tuple(
        url
        for idx, spec in enumerate(specs)
        if (
            url := _rewrite_container_spec(
                spec,
                parsed[idx],
                resolved_project,
                mount_by_host,
            )
        )
        is not None
    )
    return PreparedRequirements(
        rewritten_specs=rewritten,
        extra_mounts=tuple(mount_by_host.items()),
    )


# --- Pure argv builders ---


def _pip_install_prefix() -> str:
    """Shell prefix that installs staged deps into ``PYTHON_TARGET_MOUNT``."""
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


def build_spark_argv(
    job: GlueJobProject,
    job_args: Sequence[str],
    *,
    install_deps: bool = False,
    wrapper_path: str = RUN_WRAPPER_MOUNT,
) -> list[str]:
    """Build ``spark-submit`` argv (optionally preceded by pip install)."""
    script_path = project_path(job.project_dir, job.script)
    has_job_name = any(
        token == "--JOB_NAME"  # noqa: S105  # nosec B105
        or token.startswith("--JOB_NAME=")
        for token in job_args
    )
    args = (
        list(job_args) if has_job_name else ["--JOB_NAME", job.name, *job_args]
    )
    submit = ["spark-submit", wrapper_path, script_path, *args]
    if not install_deps:
        return submit
    cmd = (
        f"{_pip_install_prefix()} && "
        f"export PYTHONPATH={shlex_quote(PYTHON_TARGET_MOUNT)}:$PYTHONPATH && "
        f"{shlex_join(submit)}"
    )
    return ["-c", cmd]


def build_pytest_argv(
    job: GlueJobProject,
    pytest_args: Sequence[str],
    *,
    install_deps: bool = False,
) -> list[str]:
    """Build ``-c`` tokens to run ``pytest`` (failing fast on pip error)."""
    source_mount = project_path(job.project_dir, job.source_dir)
    targets = _pytest_targets(job.project_dir, job.tests_dir, pytest_args)
    if not install_deps:
        cmd = (
            f"export PYTHONPATH={shlex_quote(source_mount)}:$PYTHONPATH; "
            f"python3 -m pytest {shlex_join(targets)}"
        )
        return ["-c", cmd]
    cmd = (
        f"{_pip_install_prefix()} && "
        f"export PYTHONPATH={shlex_quote(PYTHON_TARGET_MOUNT)}:"
        f"{shlex_quote(source_mount)}:$PYTHONPATH && "
        f"python3 -m pytest {shlex_join(targets)}"
    )
    return ["-c", cmd]


def build_pip_argv(pip_args: Sequence[str]) -> list[str]:
    """Build ``-c`` tokens to run ``pip`` in the Glue image entrypoint."""
    return ["-c", f"python3 -m pip {shlex_join(pip_args)}"]


def build_run_argv(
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


def _pip_conf_section_and_option(key: str) -> tuple[str, str] | None:
    """Map a pip configuration key to ``(section, option)``, or skip."""
    normalized = key.replace(":env:.", "global.", 1)
    section, _, option = normalized.partition(".")
    if not option or option in _PIP_CONFIG_SKIP_KEYS:
        return None
    return section, option


def _merged_pip_configuration() -> dict[str, object]:
    """Load host pip settings merged in pip override order."""
    configuration = Configuration(isolated=False)
    try:
        configuration.load()
    except (ConfigurationFileCouldNotBeLoaded, ConfigurationError) as exc:
        raise DockerError(str(exc)) from exc
    return {
        key: value
        for variant in OVERRIDE_ORDER
        for bucket in configuration.get_values_in_config(variant).values()
        for key, value in bucket.items()
    }


def _write_pip_conf_ini(sections: dict[str, dict[str, str]]) -> str:
    """Serialize section map to ``pip.conf`` INI text."""
    if not sections:
        return ""
    parser = ConfigParser(interpolation=None)
    parser.read_dict(sections)
    buffer = StringIO()
    parser.write(buffer, space_around_delimiters=True)
    return buffer.getvalue()


def _pip_conf_ini_from_merged(merged: dict[str, object]) -> str:
    """Build ``pip.conf`` INI text from merged pip configuration keys."""
    sections: dict[str, dict[str, str]] = {}
    for key, value in merged.items():
        parsed = _pip_conf_section_and_option(key)
        if parsed is None:
            continue
        section, option = parsed
        sections.setdefault(section, {})[option] = str(value)
    return _write_pip_conf_ini(sections)


@contextmanager
def _host_pip_config_bind() -> Generator[
    tuple[tuple[Path, str], tuple[str, ...]],
    None,
    None,
]:
    """Yield a ``pip.conf`` mount pair and ``PIP_CONFIG_FILE`` env token."""
    ini = _pip_conf_ini_from_merged(_merged_pip_configuration())
    with TemporaryDirectory() as tmp:
        conf_path = Path(tmp) / "pip.conf"
        _ = conf_path.write_text(ini, encoding="utf-8")
        yield (
            (conf_path, PIP_CONFIG_MOUNT),
            (f"PIP_CONFIG_FILE={PIP_CONFIG_MOUNT}",),
        )


# --- Subprocess shells ---


def _ensure_docker_available() -> None:
    if which("docker") is None:
        msg = "docker not found in PATH"
        raise DockerError(msg)


def run_container(argv: Sequence[str]) -> int:
    """Run ``docker`` and pass stdout/stderr through unchanged."""
    _ensure_docker_available()
    try:
        return subprocess_run(  # noqa: S603
            argv,
            check=False,
            shell=False,
        ).returncode  # nosec B603
    except OSError as exc:
        raise DockerError(str(exc)) from exc


def run_container_capture(argv: Sequence[str]) -> CompletedProcess[str]:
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
    except OSError as exc:
        raise DockerError(str(exc)) from exc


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
    prepared = prepare_container_requirements(
        job.dependencies,
        job.project_dir,
    )
    with (
        pip_workspace(
            prepared.rewritten_specs,
            policy.constraint_pins,
            container_writable=True,
        ) as work,
        _host_pip_config_bind() as (pip_conf_mount, env_forwards),
    ):
        yield build_run_argv(
            job,
            container_command,
            platform=platform,
            extra_volumes=[
                *extra_volumes,
                (work, PIP_WORK_MOUNT),
                *prepared.extra_mounts,
                pip_conf_mount,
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

    Uses fixed container mount paths directly. Raises :exc:`DockerError` on
    Docker CLI/daemon failures (exit ``125``/``126``/``127``) and
    :exc:`PipError` on other non-zero exits.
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
        build_pip_argv(pip_args),
        platform=job.runtime.worker_docker_platform,
        extra_volumes=[(wheels_dir.parent, GLUEWHEELS_STAGING_MOUNT)],
    ) as argv:
        result = run_container_capture(argv)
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
        return run_container(
            build_run_argv(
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
        return run_container(argv)


def run(
    job: GlueJobProject,
    *job_args: str,
    platform: Literal["native", "worker"] = "native",
) -> int:
    """Run the Glue job in the official AWS Glue local Docker image."""
    docker_platform = (
        None if platform == "native" else job.runtime.worker_docker_platform
    )
    cmd = build_spark_argv(
        job,
        job_args,
        install_deps=bool(job.dependencies),
    )
    wrapper = files("aws_glue_toolkit").joinpath("run_wrapper.py")
    with as_file(wrapper) as wrapper_host:
        return _launch_glue_command(
            job,
            cmd,
            platform=docker_platform,
            extra_volumes=[(Path(wrapper_host), RUN_WRAPPER_MOUNT)],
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
    cmd = build_pytest_argv(
        job,
        pytest_args,
        install_deps=bool(job.dependencies),
    )
    return _launch_glue_command(job, cmd, platform=docker_platform)
