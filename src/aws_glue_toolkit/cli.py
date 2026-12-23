"""``gtk`` — CLI for Glue job wheel packaging and local runs.

Commands:

- ``build`` — ``--mode host`` (default) or ``container``
- ``run`` / ``test`` — ``--platform native`` (default) or ``worker``

Example::

    gtk build ./my-glue-job
    gtk build ./my-glue-job --mode container
    gtk run ./my-glue-job
    gtk run ./my-glue-job --platform worker
    gtk test ./my-glue-job
    gtk test ./my-glue-job --platform worker

"""

from __future__ import annotations

import sys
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
from aws_glue_toolkit.config import UnsupportedGlueVersionError, load_pyproject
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
        "run|test --platform chooses Glue image arch (native|worker)."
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
        ),
        GtkExitCode.CONFIG,
    ),
)

# RequirementPreparationError subclasses ValueError, so it must precede it.
_RUN_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    ((RequirementPreparationError, ValueError), GtkExitCode.CONFIG),
    ((PipError,), GtkExitCode.DATAERR),
)

_BUILD_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    ((RequirementPreparationError,), GtkExitCode.CONFIG),
    ((PipError,), GtkExitCode.DATAERR),
    ((OSError,), GtkExitCode.SOFTWARE),
)


def _format_error_message(
    err: BaseException,
    *,
    worker_platform: str | None,
) -> str:
    """Format a plain-text error message, adding QEMU hint when relevant."""
    message = str(err)
    if isinstance(err, DockerError) and worker_platform is not None:
        return (
            f"{message}\n"
            f"Could not run worker-arch Docker ({worker_platform}). "
            "On ARM hosts this usually needs QEMU (or an amd64 machine)."
        )
    return message


def _map_error(
    err: BaseException,
    rules: Sequence[_ErrorRule],
    *,
    worker_platform: str | None = None,
) -> tuple[int, str] | None:
    """Map ``err`` to ``(exit_code, message)`` using ordered ``rules``."""
    for exc_types, code in rules:
        if isinstance(err, exc_types):
            return int(code), _format_error_message(
                err,
                worker_platform=worker_platform,
            )
    return None


def _call_with_error_handling(
    action: Callable[[], T],
    rules: Sequence[_ErrorRule],
    *,
    worker_platform: str | None = None,
) -> T | int:
    """Call ``action``, writing error text and returning exit code on match."""
    try:
        return action()
    except Exception as err:
        mapped = _map_error(err, rules, worker_platform=worker_platform)
        if mapped is None:
            raise
        code, message = mapped
        _ = sys.stderr.write(f"{message}\n")
        return code


def _run_job_command(
    job_dir: Path,
    rules: Sequence[_ErrorRule],
    invoke: Callable[[GlueJobProject], int],
    *,
    use_worker_platform: bool,
) -> int:
    """Load job and invoke ``invoke`` with command error handling."""
    loaded = _call_with_error_handling(
        lambda: load_pyproject(job_dir),
        _LOAD_ERROR_RULES,
    )
    if isinstance(loaded, int):
        return loaded
    worker_platform = (
        loaded.runtime.worker_docker_platform if use_worker_platform else None
    )
    return _call_with_error_handling(
        lambda: invoke(loaded),
        rules,
        worker_platform=worker_platform,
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
                "(worker-arch; needs Docker)."
            ),
        ),
    ] = "host",
) -> int:
    """Build gluewheels and dependencies zips under the job directory.

    Writes ``{name}-{version}.dependencies.zip`` and
    ``{name}-{version}.gluewheels.zip``. Default ``--mode host`` resolves and
    bundles portable wheels on the host; ``--mode container`` builds wheels in
    the worker-arch Glue image. Omits any package whose resolved version
    matches a Glue image pin.
    """

    def _run_build(job: GlueJobProject) -> int:
        project_dir = build_job(job, mode=mode)
        _ = sys.stdout.write(f"Wrote zip files to {project_dir}.\n")
        return 0

    return _run_job_command(
        job_dir,
        _BUILD_ERROR_RULES,
        _run_build,
        use_worker_platform=mode == "container",
    )


@app.command
def run(
    job_dir: DirectoryPath = _DEFAULT_JOB_DIR,
    /,
    *job_args: Annotated[str, Parameter(allow_leading_hyphen=True)],
    platform: Annotated[
        Literal["native", "worker"],
        Parameter(
            name="--platform",
            help=(
                "native (default; host arch via Docker multi-arch) or "
                "worker (Glue job workers; may need QEMU on ARM)."
            ),
        ),
    ] = "native",
) -> int:
    """Run the job in the official AWS Glue local Docker image.

    Installs job dependencies into the ephemeral container when present.
    Passes ``--JOB_NAME`` from ``project.name`` unless overridden.
    Forwards additional tokens after ``job_dir`` to the job for
    ``getResolvedOptions``. Container stdout and stderr pass through unchanged.
    """
    return _run_job_command(
        job_dir,
        _RUN_ERROR_RULES,
        lambda job: docker_run(job, *job_args, platform=platform),
        use_worker_platform=platform == "worker",
    )


@app.command(name="test")
def pytest_command(
    job_dir: DirectoryPath = _DEFAULT_JOB_DIR,
    /,
    *pytest_args: Annotated[str, Parameter(allow_leading_hyphen=True)],
    platform: Annotated[
        Literal["native", "worker"],
        Parameter(
            name="--platform",
            help=(
                "native (default; host arch via Docker multi-arch) or "
                "worker (Glue job workers; may need QEMU on ARM)."
            ),
        ),
    ] = "native",
) -> int:
    """Run pytest in the official AWS Glue local Docker image.

    Installs job dependencies into the ephemeral container when present.
    Uses ``tool.aws-glue-toolkit.tests`` and sets ``PYTHONPATH`` to
    ``source`` (and the pip install target when job dependencies are
    present). Forwards additional tokens after ``job_dir`` to ``pytest``.
    Container stdout and stderr pass through unchanged.
    """
    return _run_job_command(
        job_dir,
        _RUN_ERROR_RULES,
        lambda job: docker_run_tests(job, *pytest_args, platform=platform),
        use_worker_platform=platform == "worker",
    )
