"""Glue job ``pyproject.toml`` loading and bundled runtime metadata.

Combines TOML validation via declarative Pydantic models with per-version
AWS Glue runtime metadata shipped at
``aws_glue_toolkit/versions/glue-{version}.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from platform import machine
from tomllib import loads as load_toml
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = [
    "GlueJobProject",
    "GlueRuntimeMetadata",
    "UnsupportedGlueVersionError",
    "UnsupportedWorkerArchError",
    "WorkerArch",
    "detect_host_worker_arch",
    "docker_platform_for",
    "load_pyproject",
    "resolve_worker_arch",
    "wheel_arch_for",
]

WorkerArch = Literal["x86_64", "arm64"]

_DEFAULT_PACKAGE_VERSION: Final[str] = "0.0.0"
_DEFAULT_TESTS_DIR: Final[str] = "tests"
_GLIBC_PATTERN: Final[str] = r"^\d+\.\d+$"
_ARCH_WHEEL_MAP: Final[dict[WorkerArch, str]] = {
    "x86_64": "x86_64",
    "arm64": "aarch64",
}
_ARCH_DOCKER_MAP: Final[dict[WorkerArch, str]] = {
    "x86_64": "linux/amd64",
    "arm64": "linux/arm64",
}

# --- Errors ---


class UnsupportedGlueVersionError(Exception):
    """Raised when no bundled ``glue-{version}.json`` exists.

    Attributes:
        glue_version: The version string that was requested.

    """

    glue_version: str

    def __init__(self, glue_version: str) -> None:
        """Store the unsupported ``glue_version``."""
        self.glue_version = glue_version
        super().__init__(f"unsupported glue version: {glue_version!r}")


class UnsupportedWorkerArchError(Exception):
    """Raised when ``worker_arch`` is unsupported for a Glue release.

    Attributes:
        glue_version: Target Glue version string.
        worker_arch: Requested worker architecture string.
        supported_worker_arches: Valid architectures for ``glue_version``.

    """

    glue_version: str
    worker_arch: str
    supported_worker_arches: tuple[WorkerArch, ...]

    def __init__(
        self,
        glue_version: str,
        worker_arch: str,
        supported_worker_arches: tuple[WorkerArch, ...],
    ) -> None:
        """Store unsupported architecture details."""
        self.glue_version = glue_version
        self.worker_arch = worker_arch
        self.supported_worker_arches = supported_worker_arches
        supported = ", ".join(supported_worker_arches)
        msg = (
            f"unsupported worker_arch {worker_arch!r} for "
            f"Glue {glue_version} (supported: {supported})"
        )
        super().__init__(msg)


# --- Architecture helpers ---


def wheel_arch_for(arch: WorkerArch) -> str:
    """Return the PEP 600 wheel architecture tag for ``arch``."""
    return _ARCH_WHEEL_MAP[arch]


def docker_platform_for(arch: WorkerArch) -> str:
    """Return the Docker ``--platform`` value for ``arch``."""
    return _ARCH_DOCKER_MAP[arch]


def detect_host_worker_arch() -> WorkerArch | None:
    """Return the host CPU architecture as a ``WorkerArch``, or ``None``."""
    normalized = machine().lower()
    if normalized in {"x86_64", "amd64"}:
        return "x86_64"
    if normalized in {"arm64", "aarch64"}:
        return "arm64"
    return None


def resolve_worker_arch(
    runtime: GlueRuntimeMetadata,
    requested: WorkerArch | None,
) -> WorkerArch:
    """Resolve and validate ``requested`` against ``runtime``.

    Args:
        runtime: Bundled Glue runtime metadata.
        requested: Explicit ``worker_arch``, or ``None`` for release default.

    Returns:
        Validated ``WorkerArch``.

    Raises:
        UnsupportedWorkerArchError: ``arch`` is not supported by ``runtime``.

    """
    arch = runtime.default_worker_arch if requested is None else requested
    if arch not in runtime.supported_worker_arches:
        raise UnsupportedWorkerArchError(
            runtime.glue_version,
            arch,
            runtime.supported_worker_arches,
        )
    return arch


# --- Data ---


@dataclass(frozen=True, slots=True, kw_only=True)
class GlueCoreEngines:
    """Spark, Python, and Scala versions for one Glue release."""

    spark: str
    python: str
    scala: str


@dataclass(frozen=True, slots=True, kw_only=True)
class GlueRuntimeMetadata:
    """Runtime snapshot for one Glue release.

    Attributes:
        glue_version: Glue version string (e.g. ``"5.1"``).
        core_engines: Spark, Python, and Scala versions.
        default_worker_arch: Default Glue worker architecture.
        supported_worker_arches: Architectures supported by this release.
        glibc: Target OS ``glibc`` version (``major.minor``).
        python_packages: Preinstalled package name -> version pins.
        docker_image: Official AWS Glue local Docker image reference.

    """

    glue_version: str
    core_engines: GlueCoreEngines
    default_worker_arch: WorkerArch
    supported_worker_arches: tuple[WorkerArch, ...]
    glibc: str
    python_packages: Mapping[str, str]
    docker_image: str


@dataclass(frozen=True, slots=True)
class GlueJobProject:
    """Resolved job configuration loaded from ``pyproject.toml``.

    Attributes:
        name: ``[project].name``.
        version: ``[project].version`` (defaults to
            ``_DEFAULT_PACKAGE_VERSION``).
        project_dir: Directory containing ``pyproject.toml``.
        source_dir: Resolved ``project_dir / source``.
        script: Resolved entry script path under ``source_dir``.
        tests_dir: Resolved ``project_dir / tests``.
        dependencies: ``[project].dependencies`` followed by
            ``[tool.aws-glue-toolkit].dependencies``.
        runtime: Bundled Glue runtime metadata for ``glue_version``.
        worker_arch: Resolved Glue worker architecture for the job.

    """

    name: str
    version: str
    project_dir: Path
    source_dir: Path
    script: Path
    tests_dir: Path
    dependencies: tuple[str, ...]
    runtime: GlueRuntimeMetadata
    worker_arch: WorkerArch

    @property
    def dependencies_zip_filename(self) -> str:
        """File name ``{name}-{version}.dependencies.zip``."""
        return f"{self.name}-{self.version}.dependencies.zip"

    @property
    def gluewheels_zip_filename(self) -> str:
        """File name ``{name}-{version}.gluewheels.zip``."""
        return f"{self.name}-{self.version}.gluewheels.zip"


# --- Pydantic schema (private) ---


class _Project(BaseModel):
    """``[project]`` table (PEP 621 subset)."""

    model_config = ConfigDict(extra="ignore")

    name: str
    version: str = _DEFAULT_PACKAGE_VERSION
    dependencies: list[str] = Field(default_factory=list)


class _AwsGlueToolkit(BaseModel):
    """``[tool.aws-glue-toolkit]`` table."""

    model_config = ConfigDict(extra="ignore")

    glue_version: str
    source: str
    script: str
    tests: str = _DEFAULT_TESTS_DIR
    worker_arch: WorkerArch | None = None
    dependencies: list[str] = Field(default_factory=list)


class _Tool(BaseModel):
    """``[tool]`` table."""

    model_config = ConfigDict(extra="ignore")

    aws_glue_toolkit: _AwsGlueToolkit = Field(
        validation_alias="aws-glue-toolkit",
    )


class _PyProject(BaseModel):
    """Root model for one ``pyproject.toml``."""

    model_config = ConfigDict(extra="ignore")

    project: _Project
    tool: _Tool


class _CoreEnginesJson(BaseModel):
    """``core_engines`` object inside ``glue-{version}.json``."""

    model_config = ConfigDict(extra="ignore")

    spark: str
    python: str
    scala: str


class _RuntimeMetadataJson(BaseModel):
    """Bundled runtime snapshot schema for ``glue-{version}.json``."""

    model_config = ConfigDict(extra="ignore")

    glue_version: str
    core_engines: _CoreEnginesJson
    default_worker_arch: WorkerArch
    supported_worker_arches: tuple[WorkerArch, ...] = Field(min_length=1)
    glibc: str = Field(pattern=_GLIBC_PATTERN)
    python_packages: dict[str, str]
    docker_image: str


# --- Imperative shell ---


def _load_runtime(glue_version: str) -> GlueRuntimeMetadata:
    """Load bundled metadata for one Glue release.

    Args:
        glue_version: Glue version string (e.g. ``"5.1"``).

    Returns:
        Resolved runtime metadata for ``glue_version``.

    Raises:
        UnsupportedGlueVersionError: No bundled JSON for ``glue_version``.
        pydantic.ValidationError: Bundled JSON failed schema validation.
        ValueError: ``default_worker_arch`` not in ``supported_worker_arches``.

    """
    resource = files("aws_glue_toolkit").joinpath(
        "versions",
        f"glue-{glue_version}.json",
    )
    if not resource.is_file():
        raise UnsupportedGlueVersionError(glue_version)

    data = _RuntimeMetadataJson.model_validate_json(
        resource.read_text(encoding="utf-8"),
    )
    if data.default_worker_arch not in data.supported_worker_arches:
        msg = (
            f"default_worker_arch {data.default_worker_arch!r} is not "
            f"in supported_worker_arches for Glue {glue_version}"
        )
        raise ValueError(msg)
    return GlueRuntimeMetadata(
        glue_version=data.glue_version,
        core_engines=GlueCoreEngines(
            spark=data.core_engines.spark,
            python=data.core_engines.python,
            scala=data.core_engines.scala,
        ),
        default_worker_arch=data.default_worker_arch,
        supported_worker_arches=data.supported_worker_arches,
        glibc=data.glibc,
        python_packages=data.python_packages,
        docker_image=data.docker_image,
    )


def _validate_job_layout(
    project_dir: Path,
    toolkit: _AwsGlueToolkit,
) -> tuple[Path, Path]:
    """Verify ``source`` directory and entry ``script`` exist on disk."""
    source_dir = project_dir / toolkit.source
    if not source_dir.is_dir():
        msg = f"source directory not found: {source_dir}"
        raise ValueError(msg)
    script_path = source_dir / toolkit.script
    if not script_path.is_file():
        msg = f"script not found: {script_path}"
        raise ValueError(msg)
    return source_dir, script_path


def load_pyproject(project_dir: Path) -> GlueJobProject:
    """Load ``project_dir/pyproject.toml`` and resolve job configuration.

    Args:
        project_dir: Directory containing the job ``pyproject.toml``.

    Returns:
        Resolved job configuration with bundled Glue runtime metadata.

    Raises:
        FileNotFoundError: No ``pyproject.toml`` in ``project_dir``.
        OSError: ``pyproject.toml`` could not be read.
        TOMLDecodeError: TOML syntax error.
        pydantic.ValidationError: Document failed schema validation.
        ValueError: ``source`` directory or entry ``script`` is missing.
        UnsupportedGlueVersionError: No bundled metadata for ``glue_version``.
        UnsupportedWorkerArchError: ``worker_arch`` is not supported for
            ``glue_version``.

    """
    text = (project_dir / "pyproject.toml").read_text(encoding="utf-8")
    parsed = _PyProject.model_validate(load_toml(text))
    toolkit = parsed.tool.aws_glue_toolkit
    source_dir, script_path = _validate_job_layout(project_dir, toolkit)
    runtime = _load_runtime(toolkit.glue_version)
    worker_arch = resolve_worker_arch(runtime, toolkit.worker_arch)
    return GlueJobProject(
        name=parsed.project.name,
        version=parsed.project.version,
        project_dir=project_dir,
        source_dir=source_dir,
        script=script_path,
        tests_dir=project_dir / toolkit.tests,
        dependencies=(*parsed.project.dependencies, *toolkit.dependencies),
        runtime=runtime,
        worker_arch=worker_arch,
    )
