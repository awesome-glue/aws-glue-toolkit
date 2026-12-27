"""``gtk`` — CLI for Glue job wheel packaging and local runs.

Commands:

- ``build`` — ``--mode host`` (default) or ``container``, optional
  ``--worker-arch x86_64|arm64`` (defaults to ``pyproject.toml``)
- ``run`` / ``test`` — optional ``--worker-arch x86_64|arm64`` (defaults to
  host native architecture)

Example::

    gtk build ./my-glue-job
    gtk build ./my-glue-job --mode container --worker-arch arm64
    gtk run ./my-glue-job
    gtk run ./my-glue-job --worker-arch x86_64
    gtk test ./my-glue-job
    gtk test ./my-glue-job --worker-arch arm64

"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from tomllib import TOMLDecodeError
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

from cyclopts import App, Parameter
from pydantic import ValidationError
from pydantic.types import (
    DirectoryPath,  # noqa: TC002  # CLI coercion needs runtime type
)

from aws_glue_toolkit.build import build as build_job
from aws_glue_toolkit.config import (
    UnsupportedGlueVersionError,
    UnsupportedWorkerArchError,
    WorkerArch,  # noqa: TC001  # CLI coercion needs runtime type
    detect_host_worker_arch,
    docker_platform_for,
    load_pyproject,
    resolve_worker_arch,
)
from aws_glue_toolkit.dependencies import (
    PipError,
    RequirementPreparationError,
)
from aws_glue_toolkit.docker import (
    DockerError,
    run as docker_run,
    run_tests as docker_run_tests,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from aws_glue_toolkit.config import GlueJobProject

__all__ = ["app"]

T = TypeVar("T")

# --- App ---

app = App(
    help=(
        "AWS Glue development lifecycle toolkit. "
        "build --mode chooses where pip runs (host|container); "
        "--worker-arch selects the Glue worker CPU architecture "
        "(x86_64|arm64)."
    ),
    result_action="print_non_int_sys_exit",
)

# --- Exit codes & error dispatch tables ---


class GtkExitCode(IntEnum):
    """Process exit codes returned by ``gtk`` subcommands on failure.

    Values follow BSD ``sysexits.h`` (64-78): ``0`` is success, ``1`` is
    reserved for unhandled failures.
    """

    DATAERR = 65  # pip or dependency failure (build, run, test)
    NOINPUT = 66  # cannot read pyproject.toml
    UNAVAILABLE = 69  # docker unavailable or launch failure
    SOFTWARE = 70  # build: zip or host packaging failure
    CONFIG = 78  # invalid or unsupported job config


_ErrorRule = tuple[tuple[type[BaseException], ...], GtkExitCode]

_LOAD_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((FileNotFoundError, OSError), GtkExitCode.NOINPUT),
    (
        (
            TOMLDecodeError,
            ValidationError,
            ValueError,
            UnsupportedGlueVersionError,
            UnsupportedWorkerArchError,
        ),
        GtkExitCode.CONFIG,
    ),
)

# RequirementPreparationError subclasses ValueError, so it must precede it.
_RUN_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    (
        (RequirementPreparationError, UnsupportedWorkerArchError, ValueError),
        GtkExitCode.CONFIG,
    ),
    ((PipError,), GtkExitCode.DATAERR),
)

_BUILD_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    (
        (RequirementPreparationError, UnsupportedWorkerArchError),
        GtkExitCode.CONFIG,
    ),
    ((PipError,), GtkExitCode.DATAERR),
    ((OSError,), GtkExitCode.SOFTWARE),
)


def _format_cross_arch_hint(target_arch: WorkerArch) -> str | None:
    """Return a cross-arch Docker hint when host differs from target."""
    host_arch = detect_host_worker_arch()
    if host_arch is None or host_arch == target_arch:
        return None
    docker_platform = docker_platform_for(target_arch)
    return (
        f"Could not run {target_arch} Docker ({docker_platform}) "
        f"on this {host_arch} host. Cross-architecture runs require "
        "QEMU emulation (or Rosetta on Apple Silicon for linux/amd64) "
        f"or a matching {target_arch} host."
    )


@dataclass(frozen=True, slots=True)
class _CommandArch:
    """Architecture resolution options for a single CLI invocation."""

    worker_arch: WorkerArch | None
    resolve_for_build: bool
    use_docker_target_arch: bool


def _emit_mismatch_notice(project_worker_arch: WorkerArch) -> None:
    """Warn on stderr when a native run differs from project worker_arch."""
    host_arch = detect_host_worker_arch()
    if host_arch is not None and host_arch != project_worker_arch:
        msg = (
            f"Note: running native {host_arch} container "
            f"(project worker_arch is {project_worker_arch}); "
            f"pass --worker-arch {project_worker_arch} for worker parity.\n"
        )
        _ = sys.stderr.write(msg)


def _resolve_command_arch(
    job: GlueJobProject,
    worker_arch: WorkerArch | None,
    *,
    resolve_for_build: bool,
) -> WorkerArch | None:
    """Resolve CLI ``--worker-arch`` for build or run/test."""
    if resolve_for_build:
        requested = job.worker_arch if worker_arch is None else worker_arch
        return resolve_worker_arch(job.runtime, requested)
    if worker_arch is not None:
        return resolve_worker_arch(job.runtime, worker_arch)
    return None


def _call_with_error_handling(
    action: Callable[[], T],
    rules: Sequence[_ErrorRule],
    *,
    target_arch: WorkerArch | None = None,
) -> T | int:
    """Call ``action``, writing error text and returning exit code on match."""
    try:
        return action()
    except Exception as err:
        code = next(
            (c for exc_types, c in rules if isinstance(err, exc_types)),
            None,
        )
        if code is None:
            raise
        message = str(err)
        if isinstance(err, DockerError) and target_arch is not None:
            hint = _format_cross_arch_hint(target_arch)
            if hint is not None:
                message = f"{message}\n{hint}"
        _ = sys.stderr.write(f"{message}\n")
        return int(code)


def _run_job_command(
    job_dir: Path,
    rules: Sequence[_ErrorRule],
    invoke: Callable[[GlueJobProject, WorkerArch | None], int],
    *,
    arch_options: _CommandArch,
) -> int:
    """Load job, resolve arch, and invoke ``invoke`` with error handling."""
    loaded = _call_with_error_handling(
        lambda: load_pyproject(job_dir),
        _LOAD_ERROR_RULES,
    )
    if isinstance(loaded, int):
        return loaded

    def _resolve() -> WorkerArch | None:
        return _resolve_command_arch(
            loaded,
            arch_options.worker_arch,
            resolve_for_build=arch_options.resolve_for_build,
        )

    selected_arch: WorkerArch | int | None = _call_with_error_handling(
        _resolve,
        _LOAD_ERROR_RULES,
    )
    if isinstance(selected_arch, int):
        return selected_arch
    if not arch_options.resolve_for_build and selected_arch is None:
        _emit_mismatch_notice(loaded.worker_arch)
    return _call_with_error_handling(
        lambda: invoke(loaded, selected_arch),
        rules,
        target_arch=(
            selected_arch if arch_options.use_docker_target_arch else None
        ),
    )


# --- Commands ---

_DEFAULT_JOB_DIR: DirectoryPath = Path()


@app.command
def build(
    job_dir: DirectoryPath = _DEFAULT_JOB_DIR,
    /,
    mode: Annotated[
        Literal["host", "container"],
        Parameter(
            name="--mode",
            help=(
                "host pip (default) or Glue container "
                "(target worker_arch; needs Docker)."
            ),
        ),
    ] = "host",
    worker_arch: Annotated[
        WorkerArch | None,
        Parameter(
            name="--worker-arch",
            help=(
                "Target Glue worker CPU architecture (x86_64|arm64); "
                "defaults to pyproject.toml worker_arch."
            ),
        ),
    ] = None,
) -> int:
    """Build gluewheels and dependencies zips under the job directory.

    Writes ``{name}-{version}.dependencies.zip`` and
    ``{name}-{version}.gluewheels.zip``. Default ``--mode host`` resolves and
    bundles portable wheels on the host; ``--mode container`` builds wheels in
    the target-arch Glue image. Omits any package whose resolved version
    matches a Glue image pin.
    """

    def _run_build(
        job: GlueJobProject,
        selected_arch: WorkerArch | None,
    ) -> int:
        arch = job.worker_arch if selected_arch is None else selected_arch
        project_dir = build_job(job, mode=mode, target_arch=arch)
        _ = sys.stdout.write(f"Wrote {arch} zip files to {project_dir}.\n")
        return 0

    return _run_job_command(
        job_dir,
        _BUILD_ERROR_RULES,
        _run_build,
        arch_options=_CommandArch(
            worker_arch=worker_arch,
            resolve_for_build=True,
            use_docker_target_arch=mode == "container",
        ),
    )


@app.command
def run(
    job_dir: DirectoryPath = _DEFAULT_JOB_DIR,
    /,
    *job_args: Annotated[str, Parameter(allow_leading_hyphen=True)],
    worker_arch: Annotated[
        WorkerArch | None,
        Parameter(
            name="--worker-arch",
            help=(
                "Run in Glue worker CPU architecture container "
                "(x86_64|arm64); defaults to host native architecture."
            ),
        ),
    ] = None,
) -> int:
    """Run the job in the official AWS Glue local Docker image.

    Installs job dependencies into the ephemeral container when present.
    Passes ``--JOB_NAME`` from ``project.name`` unless overridden.
    Forwards additional tokens after ``job_dir`` to the job for
    ``getResolvedOptions``. Container stdout and stderr pass through unchanged;
    when ``--worker-arch`` is omitted on a mismatched host, ``gtk`` writes a
    one-line notice to stderr before starting Docker.
    """
    return _run_job_command(
        job_dir,
        _RUN_ERROR_RULES,
        lambda job, arch: docker_run(job, *job_args, worker_arch=arch),
        arch_options=_CommandArch(
            worker_arch=worker_arch,
            resolve_for_build=False,
            use_docker_target_arch=True,
        ),
    )


@app.command(name="test")
def pytest_command(
    job_dir: DirectoryPath = _DEFAULT_JOB_DIR,
    /,
    *pytest_args: Annotated[str, Parameter(allow_leading_hyphen=True)],
    worker_arch: Annotated[
        WorkerArch | None,
        Parameter(
            name="--worker-arch",
            help=(
                "Run in Glue worker CPU architecture container "
                "(x86_64|arm64); defaults to host native architecture."
            ),
        ),
    ] = None,
) -> int:
    """Run pytest in the official AWS Glue local Docker image.

    Installs job dependencies into the ephemeral container when present.
    Uses ``tool.aws-glue-toolkit.tests`` and sets ``PYTHONPATH`` to
    ``source`` (and the pip install target when job dependencies are
    present). Forwards additional tokens after ``job_dir`` to ``pytest``.
    Container stdout and stderr pass through unchanged; when ``--worker-arch``
    is omitted on a mismatched host, ``gtk`` writes a one-line notice to
    stderr before starting Docker.
    """
    return _run_job_command(
        job_dir,
        _RUN_ERROR_RULES,
        lambda job, arch: docker_run_tests(
            job,
            *pytest_args,
            worker_arch=arch,
        ),
        arch_options=_CommandArch(
            worker_arch=worker_arch,
            resolve_for_build=False,
            use_docker_target_arch=True,
        ),
    )
