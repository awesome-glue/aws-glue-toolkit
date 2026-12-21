"""Docker-free dependency parsing, pin policy, and pip workspaces.

Pure helpers validate PEP 508 specs, resolve host ``file:`` URLs, and compute
Glue image constraint/omit policies. :func:`pip_workspace` stages temporary
``requirements.in`` and ``constraints.txt`` files.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from aws_glue_toolkit.config import GlueRuntimeMetadata

__all__ = [
    "GlueImagePinPolicy",
    "PipError",
    "PreparedRequirements",
    "RequirementPreparationError",
    "glue_image_pin_policy",
    "parse_requirement",
    "pip_error_from_returncode",
    "pip_workspace",
    "resolve_file_dep",
    "resolve_file_deps",
]


# --- Exceptions ---


class RequirementPreparationError(ValueError):
    """A dependency spec could not be validated or resolved."""


class PipError(Exception):
    """``pip`` failed during resolution, install, or wheel bundling."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stdout: str | None = None,
        stderr: str | None = None,
    ) -> None:
        """Store failure summary and optional subprocess fields."""
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        super().__init__(message)


def pip_error_from_returncode(
    returncode: int,
    *,
    stdout: str | None = None,
    stderr: str | None = None,
) -> PipError:
    """Build :exc:`PipError` from a non-zero subprocess exit code."""
    message = (
        (stderr or "").strip()
        or (stdout or "").strip()
        or f"command exited with status {returncode}"
    )
    return PipError(
        message,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# --- Data ---


@dataclass(frozen=True, slots=True)
class PreparedRequirements:
    """Dependency specs rewritten for container or host pip."""

    rewritten_specs: tuple[str, ...]
    extra_mounts: tuple[tuple[Path, str], ...]


@dataclass(frozen=True, slots=True)
class GlueImagePinPolicy:
    """Pip constraints and gluewheels omit rules for a job resolve.

    ``omit_pins`` keys are PEP 503-canonicalized package names.
    """

    constraint_pins: Mapping[str, str]
    omit_pins: Mapping[str, str]


# --- Pure parsing & host file: resolution ---


def parse_requirement(spec: str) -> Requirement | None:
    """Parse one PEP 508 dependency spec, rejecting editables.

    Returns ``None`` for empty or whitespace-only entries.

    Raises:
        RequirementPreparationError: Editable install or invalid PEP 508 spec.

    """
    stripped = spec.strip()
    if not stripped:
        return None
    if stripped.startswith(("-e ", "--editable")):
        msg = "editable installs are not supported for Glue deployment"
        raise RequirementPreparationError(msg)
    try:
        return Requirement(stripped)
    except InvalidRequirement as err:
        msg = f"invalid dependency spec: {stripped!r}"
        raise RequirementPreparationError(msg) from err


def _resolve_file_url(url: str, project_dir: Path) -> Path:
    """Resolve a ``file:`` URL relative to ``project_dir``."""
    if url.startswith("file://"):
        raw = unquote(urlparse(url).path)
        return Path(raw).resolve()
    return (project_dir / url.removeprefix("file:")).resolve()


def resolve_file_dep(
    spec: str,
    project_dir: Path,
) -> tuple[str, Path, str] | None:
    """Return ``(stripped_spec, host_path, file_url)`` for a ``file:`` dep.

    Returns ``None`` for blank or non-``file:`` dependencies.

    Raises:
        RequirementPreparationError: Invalid spec, editable, or missing path.

    """
    req = parse_requirement(spec)
    if req is None or req.url is None or not req.url.startswith("file:"):
        return None
    host_path = _resolve_file_url(req.url, project_dir)
    if not host_path.exists():
        msg = f"dependency path does not exist: {host_path}"
        raise RequirementPreparationError(msg)
    return spec.strip(), host_path, req.url


def _resolve_one_host_spec(spec: str, project_dir: Path) -> str | None:
    """Validate one spec and rewrite ``file:`` URLs to host URIs."""
    resolved = resolve_file_dep(spec, project_dir)
    if resolved is not None:
        stripped, host_path, file_url = resolved
        return stripped.replace(file_url, host_path.as_uri(), 1)
    stripped = spec.strip()
    return stripped or None


def resolve_file_deps(
    specs: Sequence[str],
    project_dir: Path,
) -> tuple[str, ...]:
    """Validate specs and rewrite ``file:`` URLs to absolute host URIs."""
    resolved_project = project_dir.resolve()
    return tuple(
        rewritten
        for spec in specs
        if (rewritten := _resolve_one_host_spec(spec, resolved_project))
        is not None
    )


# --- Glue image pin policy ---


def _canonical_omit_pins(image_pins: Mapping[str, str]) -> dict[str, str]:
    """Return PEP 503-canonicalized ``name -> version`` omit pins."""
    omit_pins: dict[str, str] = {}
    for name, version in image_pins.items():
        canonical = str(canonicalize_name(name))
        existing = omit_pins.get(canonical)
        if existing is not None and existing != version:
            msg = (
                f"conflicting pins for {canonical!r}: "
                f"{existing!r} vs {version!r}"
            )
            raise ValueError(msg)
        omit_pins[canonical] = version
    return omit_pins


def _direct_dependency_names(specs: Sequence[str]) -> frozenset[str]:
    """Return canonical names from direct PEP 508 requirement strings."""
    names: set[str] = set()
    for spec in specs:
        req = parse_requirement(spec)
        if req is not None:
            names.add(canonicalize_name(req.name))
    return frozenset(names)


def glue_image_pin_policy(
    runtime: GlueRuntimeMetadata,
    direct_specs: Sequence[str],
) -> GlueImagePinPolicy:
    """Build constraint and omit pins for build, run, and test.

    Direct dependencies matching a Glue image package are excluded from
    ``constraint_pins`` so the job spec wins; ``omit_pins`` retains all
    canonicalized image pins.
    """
    image_pins = runtime.python_packages
    direct_names = _direct_dependency_names(direct_specs)
    constraint_pins = {
        name: version
        for name, version in image_pins.items()
        if canonicalize_name(name) not in direct_names
    }
    return GlueImagePinPolicy(
        constraint_pins=constraint_pins,
        omit_pins=_canonical_omit_pins(image_pins),
    )


# --- Imperative shell ---


@contextmanager
def pip_workspace(
    requirement_specs: Sequence[str],
    runtime_package_pins: Mapping[str, str],
    *,
    container_writable: bool = False,
) -> Generator[Path, None, None]:
    """Stage ``requirements.in`` and ``constraints.txt`` in a temp directory.

    Sets ``0o777`` permissions only when ``container_writable`` is true so
    host-only builds keep private temp-directory permissions.
    """
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        if container_writable:
            work.chmod(0o777)
        _ = (work / "requirements.in").write_text(
            "\n".join(requirement_specs),
            encoding="utf-8",
        )
        _ = (work / "constraints.txt").write_text(
            "\n".join(
                f"{name}=={version}"
                for name, version in runtime_package_pins.items()
            ),
            encoding="utf-8",
        )
        yield work
