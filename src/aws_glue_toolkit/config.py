"""Glue job ``pyproject.toml`` loading and bundled runtime metadata.

Combines TOML validation via declarative Pydantic models with per-version
AWS Glue runtime metadata shipped at
``aws_glue_toolkit/versions/glue-{version}.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from json import loads
from tomllib import loads as load_toml
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = [
    "GlueJobProject",
    "GlueRuntimeMetadata",
    "UnsupportedGlueVersionError",
    "load_pyproject",
]

_DEFAULT_PACKAGE_VERSION: Final[str] = "0.0.0"
_DEFAULT_TESTS_DIR: Final[str] = "tests"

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
        pip_platform: ``pip --platform`` tag for Glue workers.
        worker_docker_platform: Docker ``--platform`` for Glue job workers.
        python_packages: Preinstalled package name -> version pins.
        docker_image: Official AWS Glue local Docker image reference.

    """

    glue_version: str
    core_engines: GlueCoreEngines
    pip_platform: str
    worker_docker_platform: str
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

    """

    name: str
    version: str
    project_dir: Path
    source_dir: Path
    script: Path
    tests_dir: Path
    dependencies: tuple[str, ...]
    runtime: GlueRuntimeMetadata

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


# --- Imperative shell ---


def _parse_pyproject_text(text: str) -> _PyProject:
    """Parse and validate raw ``pyproject.toml`` text."""
    return _PyProject.model_validate(load_toml(text))


def _load_runtime(glue_version: str) -> GlueRuntimeMetadata:
    """Load bundled metadata for one Glue release.

    Args:
        glue_version: Glue version string (e.g. ``"5.1"``).

    Returns:
        Resolved runtime metadata for ``glue_version``.

    Raises:
        UnsupportedGlueVersionError: No bundled JSON for ``glue_version``.

    """
    resource = files("aws_glue_toolkit").joinpath(
        "versions",
        f"glue-{glue_version}.json",
    )
    if not resource.is_file():
        raise UnsupportedGlueVersionError(glue_version)

    data = loads(resource.read_text(encoding="utf-8"))
    return GlueRuntimeMetadata(
        glue_version=data["glue_version"],
        core_engines=GlueCoreEngines(
            spark=data["core_engines"]["spark"],
            python=data["core_engines"]["python"],
            scala=data["core_engines"]["scala"],
        ),
        pip_platform=data["pip_platform"],
        worker_docker_platform=data["worker_docker_platform"],
        python_packages=data["python_packages"],
        docker_image=data["docker_image"],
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

    """
    parsed = _parse_pyproject_text(
        (project_dir / "pyproject.toml").read_text(encoding="utf-8"),
    )
    toolkit = parsed.tool.aws_glue_toolkit
    source_dir, script_path = _validate_job_layout(project_dir, toolkit)
    return GlueJobProject(
        name=parsed.project.name,
        version=parsed.project.version,
        project_dir=project_dir,
        source_dir=source_dir,
        script=script_path,
        tests_dir=project_dir / toolkit.tests,
        dependencies=(*parsed.project.dependencies, *toolkit.dependencies),
        runtime=_load_runtime(toolkit.glue_version),
    )
