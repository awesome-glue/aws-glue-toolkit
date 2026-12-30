"""``gtk`` — CLI for Glue job wheel packaging and local runs.

Commands:

- ``build`` — ``--mode host`` (default) or ``container``, optional
  ``--worker-arch x86_64|arm64`` (defaults to ``pyproject.toml``)
- ``run`` / ``test`` — optional ``--worker-arch x86_64|arm64`` (omits
  ``--platform`` when unset: uses host native, or cached local tag on classic
  Docker image stores)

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
from enum import IntEnum
from pathlib import Path
from platform import machine
from tomllib import TOMLDecodeError
from typing import TYPE_CHECKING, Annotated, Final, Literal, TypeVar

from cyclopts import App, Parameter
from pydantic import ValidationError
from pydantic.types import (
    DirectoryPath,  # noqa: TC002  # CLI coercion needs runtime type
)

from aws_glue_toolkit.build import build as build_job
from aws_glue_toolkit.config import (
    DOCKER_PLATFORM,
    JobConfigError,
    UnsupportedGlueVersionError,
    UnsupportedWorkerArchError,
    WorkerArch,  # noqa: TC001  # CLI coercion needs runtime type
    load_pyproject,
    resolve_worker_arch,
)
from aws_glue_toolkit.dependencies import (
    DependencySpecError,
    PipError,
)
from aws_glue_toolkit.docker import (
    DockerError,
    run as docker_run,
    run_tests as docker_run_tests,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from aws_glue_toolkit.config import GlueCoreEngines, GlueJobProject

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
    reserved for unhandled, CLI parse, or child failures.
    """

    DATAERR = 65  # pip, wheel, cert, setup, or container signal failure
    NOINPUT = 66  # cannot read pyproject.toml
    UNAVAILABLE = 69  # docker unavailable or launch failure
    SOFTWARE = 70  # build: zip or host packaging failure
    CONFIG = 78  # invalid or unsupported job config


_ErrorRule = tuple[tuple[type[BaseException], ...], GtkExitCode]

_LOAD_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((OSError,), GtkExitCode.NOINPUT),
    (
        (
            TOMLDecodeError,
            ValidationError,
            JobConfigError,
            UnsupportedGlueVersionError,
            UnsupportedWorkerArchError,
        ),
        GtkExitCode.CONFIG,
    ),
)

_RUN_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    ((DependencySpecError, JobConfigError), GtkExitCode.CONFIG),
    ((PipError,), GtkExitCode.DATAERR),
)

_BUILD_ERROR_RULES: tuple[_ErrorRule, ...] = (
    ((DockerError,), GtkExitCode.UNAVAILABLE),
    ((DependencySpecError,), GtkExitCode.CONFIG),
    ((PipError,), GtkExitCode.DATAERR),
    ((OSError,), GtkExitCode.SOFTWARE),
)


# --- Diagnostics ---


def _detect_host_worker_arch() -> WorkerArch | None:
    """Return the host CPU architecture as a ``WorkerArch``, or ``None``."""
    normalized = machine().lower()
    if normalized in {"x86_64", "amd64"}:
        return "x86_64"
    if normalized in {"arm64", "aarch64"}:
        return "arm64"
    return None


def _format_cross_arch_hint(target_arch: WorkerArch) -> str | None:
    """Return a cross-arch Docker hint when host differs from target."""
    host_arch = _detect_host_worker_arch()
    if host_arch is None or host_arch == target_arch:
        return None
    docker_platform = DOCKER_PLATFORM[target_arch]
    return (
        f"Could not run {target_arch} Docker ({docker_platform}) "
        f"on this {host_arch} host. Cross-architecture runs require "
        "QEMU emulation (or Rosetta on Apple Silicon for linux/amd64) "
        f"or a matching {target_arch} host."
    )


def _emit_arch_mismatch_notice(project_worker_arch: WorkerArch) -> None:
    """Warn on stderr when ``--worker-arch`` is omitted on another host."""
    host_arch = _detect_host_worker_arch()
    if host_arch is not None and host_arch != project_worker_arch:
        msg = (
            f"Note: no --worker-arch passed (host is {host_arch}, "
            f"project worker-arch is {project_worker_arch}); "
            f"pass --worker-arch {project_worker_arch} for worker parity.\n"
        )
        _ = sys.stderr.write(msg)


def _emit_python_mismatch_notice(engines: GlueCoreEngines) -> None:
    """Warn on stderr when host Python differs from Glue's major.minor."""
    host_minor = (sys.version_info.major, sys.version_info.minor)
    if host_minor != engines.python_minor:
        host = f"{host_minor[0]}.{host_minor[1]}"
        target = engines.python
        msg = (
            f"Warning: host Python is {host}, target Glue Python is "
            f"{target}; run with Python {target} "
            f"(e.g. uvx --python {target} aws-glue-toolkit "
            "build ...) or --mode container if builds fail.\n"
        )
        _ = sys.stderr.write(msg)


# --- Command runners ---


_VALIDATION_ERROR_MESSAGES: Final[Mapping[str, str]] = {
    "missing": "missing required field",
    "string_type": "must be a string",
    "list_type": "must be a list",
    "model_type": "must be a table",
}


def _format_validation_error(err: ValidationError) -> str:
    """Format ``err`` as one plain line per TOML field without class names."""
    lines: list[str] = []
    for item in err.errors(include_url=False):
        loc = ".".join(str(part) for part in item["loc"])
        msg = _VALIDATION_ERROR_MESSAGES.get(item["type"], item["msg"])
        lines.append(f"{loc}: {msg}" if loc else msg)
    return "\n".join(lines)


def _format_error(
    err: Exception,
    *,
    target_arch: WorkerArch | None,
) -> str:
    """Render ``err`` as plain stderr text with optional Docker hint."""
    if isinstance(err, ValidationError):
        return _format_validation_error(err)
    message = str(err)
    if isinstance(err, DockerError) and target_arch is not None:
        hint = _format_cross_arch_hint(target_arch)
        if hint is not None:
            return f"{message}\n{hint}"
    return message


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
        message = _format_error(err, target_arch=target_arch)
        _ = sys.stderr.write(f"{message}\n")
        return int(code)


def _run_container_command(
    job_dir: Path,
    invoke: Callable[[GlueJobProject, WorkerArch | None], int],
    *,
    worker_arch: WorkerArch | None,
) -> int:
    """Load job, validate optional ``worker_arch``, and run in Docker."""
    loaded = _call_with_error_handling(
        lambda: load_pyproject(job_dir),
        _LOAD_ERROR_RULES,
    )
    if isinstance(loaded, int):
        return loaded
    selected_arch: WorkerArch | int | None = (
        None
        if worker_arch is None
        else _call_with_error_handling(
            lambda: resolve_worker_arch(loaded.runtime, worker_arch),
            _LOAD_ERROR_RULES,
        )
    )
    if isinstance(selected_arch, int):
        return selected_arch
    if selected_arch is None:
        _emit_arch_mismatch_notice(loaded.worker_arch)
    return _call_with_error_handling(
        lambda: invoke(loaded, selected_arch),
        _RUN_ERROR_RULES,
        target_arch=selected_arch,
    )


# --- Commands ---

_DEFAULT_JOB_DIR: DirectoryPath = Path()


def _invoke_build(
    job: GlueJobProject,
    *,
    mode: Literal["host", "container"],
    target_arch: WorkerArch,
) -> int:
    """Run ``build_job`` and print the output summary."""
    project_dir = build_job(job, mode=mode, target_arch=target_arch)
    _ = sys.stdout.write(
        f"Wrote {target_arch} zip files to {project_dir.resolve()}.\n",
    )
    return 0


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
                "(target worker-arch; needs Docker)."
            ),
        ),
    ] = "host",
    worker_arch: Annotated[
        WorkerArch | None,
        Parameter(
            name="--worker-arch",
            help=(
                "Target Glue worker CPU architecture (x86_64|arm64); "
                "defaults to pyproject.toml worker-arch."
            ),
        ),
    ] = None,
) -> int:
    """Build gluewheels and dependencies zips under the job directory.

    Writes ``{name}-{version}.dependencies.zip`` and
    ``{name}-{version}.gluewheels.zip`` and prints the resolved output
    directory. Default ``--mode host`` warns on stderr when host Python
    differs from Glue's ``major.minor``; ``--mode container`` builds wheels
    in the target-arch Glue image. Both modes validate wheel tags and
    ``Requires-Python`` and omit any package whose resolved version matches
    a Glue image pin.
    """
    loaded = _call_with_error_handling(
        lambda: load_pyproject(job_dir),
        _LOAD_ERROR_RULES,
    )
    if isinstance(loaded, int):
        return loaded
    arch: WorkerArch | int = _call_with_error_handling(
        lambda: resolve_worker_arch(
            loaded.runtime,
            loaded.worker_arch if worker_arch is None else worker_arch,
        ),
        _LOAD_ERROR_RULES,
    )
    if isinstance(arch, int):
        return arch
    if mode == "host":
        _emit_python_mismatch_notice(loaded.runtime.core_engines)
    return _call_with_error_handling(
        lambda: _invoke_build(loaded, mode=mode, target_arch=arch),
        _BUILD_ERROR_RULES,
        target_arch=arch if mode == "container" else None,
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
    return _run_container_command(
        job_dir,
        lambda job, arch: docker_run(job, *job_args, worker_arch=arch),
        worker_arch=worker_arch,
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
    return _run_container_command(
        job_dir,
        lambda job, arch: docker_run_tests(
            job,
            *pytest_args,
            worker_arch=arch,
        ),
        worker_arch=worker_arch,
    )
