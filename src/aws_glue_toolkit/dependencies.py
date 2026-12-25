"""Docker-free PEP 508 dependency parsing, resolution, and pin policy.

Pure helpers validate PEP 508 requirement strings, resolve host ``file:``
URLs (including ``#subdirectory=`` and preserved fragment parameters), and
compute AWS Glue runtime constraint and omit policies.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from aws_glue_toolkit.config import GlueRuntimeMetadata

__all__ = [
    "FileDependency",
    "GlueImagePinPolicy",
    "PipError",
    "RequirementPreparationError",
    "glue_image_pin_policy",
    "parse_requirement",
    "pip_error_from_returncode",
    "resolve_file_dependency",
    "rewrite_dependencies_for_host",
]


# --- Exceptions ---


class RequirementPreparationError(ValueError):
    """A dependency spec could not be validated or resolved."""


class PipError(Exception):
    """``pip`` failed during resolution, install, or wheel bundling.

    Attributes:
        returncode: Subprocess exit code, when available.
        stdout: Captured standard output from the failed command, if any.
        stderr: Captured standard error from the failed command, if any.

    """

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stdout: str | None = None,
        stderr: str | None = None,
    ) -> None:
        """Initialize the error with message and optional subprocess fields.

        Args:
            message: Human-readable failure summary.
            returncode: Subprocess exit code, when available.
            stdout: Captured standard output, when available.
            stderr: Captured standard error, when available.

        """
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
    """Build a :exc:`PipError` from a non-zero subprocess result.

    Args:
        returncode: Non-zero process exit code.
        stdout: Captured standard output, when available.
        stderr: Captured standard error, when available.

    Returns:
        :exc:`PipError` populated with the best available diagnostic text.

    """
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
class FileDependency:
    """Validated ``file:`` PEP 508 spec resolved to its host path.

    Attributes:
        spec: Original stripped PEP 508 dependency string.
        host_path: Resolved filesystem path (with ``#subdirectory=`` applied).
        file_url: Exact ``file:`` URL substring inside ``spec``.
        fragment: Remaining URL fragment parameters after extracting
            ``subdirectory``.

    """

    spec: str
    host_path: Path
    file_url: str
    fragment: str = ""

    def replace_url(self, new_url: str) -> str:
        """Replace ``file_url`` with ``new_url``, preserving any fragment.

        Args:
            new_url: Replacement base URL without a ``#`` fragment.

        Returns:
            ``spec`` with ``file_url`` substituted by ``new_url`` (plus
            ``#fragment`` when non-empty).

        """
        target = f"{new_url}#{self.fragment}" if self.fragment else new_url
        return self.spec.replace(self.file_url, target, 1)


@dataclass(frozen=True, slots=True)
class GlueImagePinPolicy:
    """Pip constraints and gluewheels omit rules for a job resolve.

    Attributes:
        constraint_pins: Image package pins passed as pip constraints,
            excluding packages named directly by the job.
        omit_pins: All image pins keyed by PEP 503-canonicalized package name.

    """

    constraint_pins: Mapping[str, str]
    omit_pins: Mapping[str, str]


# --- Pure parsing & host file: resolution ---


def parse_requirement(spec: str) -> Requirement | None:
    """Parse one PEP 508 dependency spec, rejecting editables.

    Args:
        spec: Raw PEP 508 requirement string.

    Returns:
        Parsed requirement, or ``None`` for blank/whitespace-only entries.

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


def _extract_subdirectory(fragment: str) -> tuple[str | None, str]:
    """Extract ``subdirectory`` from a URL fragment and keep other params.

    Args:
        fragment: Raw URL fragment string without the leading ``#``.

    Returns:
        Tuple of ``(subdirectory, remaining_fragment)`` where
        ``subdirectory`` is ``None`` when absent.

    Raises:
        RequirementPreparationError: Multiple or empty ``subdirectory``
            parameters were supplied.

    """
    subdirs: list[str] = []
    kept: list[str] = []
    for part in filter(None, fragment.split("&")):
        key, sep, value = part.partition("=")
        if sep and key == "subdirectory":
            subdirs.append(unquote(value))
        else:
            kept.append(part)
    if len(subdirs) > 1:
        msg = "multiple subdirectory fragments are not supported"
        raise RequirementPreparationError(msg)
    if subdirs and not subdirs[0]:
        msg = "subdirectory fragment must not be empty"
        raise RequirementPreparationError(msg)
    return (subdirs[0] if subdirs else None), "&".join(kept)


def _apply_subdirectory(base_path: Path, subdirectory: str | None) -> Path:
    """Resolve an optional ``subdirectory`` relative to ``base_path``.

    Args:
        base_path: Resolved base path from the ``file:`` URL.
        subdirectory: Optional relative subdirectory path from the fragment.

    Returns:
        Resolved target path verified to remain inside ``base_path``.

    Raises:
        RequirementPreparationError: ``subdirectory`` is absolute or escapes
            ``base_path``.

    """
    if subdirectory is None:
        return base_path
    sub_path = Path(subdirectory)
    if sub_path.is_absolute():
        msg = f"subdirectory must be relative: {subdirectory!r}"
        raise RequirementPreparationError(msg)
    resolved = (base_path / sub_path).resolve()
    if not resolved.is_relative_to(base_path):
        msg = f"subdirectory escapes base path: {subdirectory!r}"
        raise RequirementPreparationError(msg)
    return resolved


def _resolve_file_url(url: str, project_dir: Path) -> tuple[Path, str]:
    """Resolve a ``file:`` URL (including ``#subdirectory=``) and fragment.

    Args:
        url: PEP 508 ``file:`` URL string.
        project_dir: Resolved job root directory for relative ``file:`` URLs.

    Returns:
        Tuple of ``(resolved_host_path, remaining_fragment)``.

    Raises:
        RequirementPreparationError: Invalid ``subdirectory`` fragment.

    """
    parsed = urlparse(url)
    raw_path = unquote(parsed.path)
    if url.startswith("file://"):
        base_path = Path(raw_path).resolve()
    else:
        base_path = (project_dir / raw_path).resolve()
    subdirectory, remaining = _extract_subdirectory(parsed.fragment)
    return _apply_subdirectory(base_path, subdirectory), remaining


def resolve_file_dependency(
    spec: str,
    project_dir: Path,
) -> FileDependency | None:
    """Resolve one ``file:`` dependency spec to its host path.

    Args:
        spec: Raw PEP 508 requirement string.
        project_dir: Job root directory used to resolve relative paths.

    Returns:
        :class:`FileDependency` for ``file:`` dependencies, or ``None`` for
        blank or non-``file:`` entries.

    Raises:
        RequirementPreparationError: Invalid spec, editable, invalid
            ``subdirectory``, or missing path.

    """
    requirement = parse_requirement(spec)
    if (
        requirement is None
        or requirement.url is None
        or not requirement.url.startswith("file:")
    ):
        return None
    host_path, fragment = _resolve_file_url(requirement.url, project_dir)
    if not host_path.exists():
        msg = f"dependency path does not exist: {host_path}"
        raise RequirementPreparationError(msg)
    return FileDependency(
        spec=spec.strip(),
        host_path=host_path,
        file_url=requirement.url,
        fragment=fragment,
    )


def rewrite_dependencies_for_host(
    specs: Sequence[str],
    project_dir: Path,
) -> tuple[str, ...]:
    """Validate dependencies and rewrite ``file:`` URLs to host URIs.

    Args:
        specs: Raw PEP 508 dependency strings.
        project_dir: Job root directory for resolving relative ``file:`` URLs.

    Returns:
        Tuple of non-blank dependency strings ready for host ``pip``.

    Raises:
        RequirementPreparationError: Any dependency spec could not be prepared.

    """
    resolved_project = project_dir.resolve()
    rewritten: list[str] = []
    for spec in specs:
        resolved = resolve_file_dependency(spec, resolved_project)
        if resolved is not None:
            rewritten.append(resolved.replace_url(resolved.host_path.as_uri()))
        elif stripped := spec.strip():
            rewritten.append(stripped)
    return tuple(rewritten)


# --- Glue image pin policy ---


def _canonicalize_omit_pins(image_pins: Mapping[str, str]) -> dict[str, str]:
    """Canonicalize image pin names (PEP 503) and reject conflicts.

    Args:
        image_pins: Mapping of raw package names to version strings.

    Returns:
        Mapping keyed by canonicalized package names.

    Raises:
        ValueError: Two raw names normalize to the same key with different
            versions.

    """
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


def glue_image_pin_policy(
    runtime: GlueRuntimeMetadata,
    direct_specs: Sequence[str],
) -> GlueImagePinPolicy:
    """Build constraint and omit pins for build, run, and test.

    Direct dependencies matching a Glue image package are excluded from
    ``constraint_pins`` so the job spec wins; ``omit_pins`` retains all
    canonicalized image pins.

    Args:
        runtime: Bundled Glue runtime metadata containing image pins.
        direct_specs: Job direct PEP 508 dependency strings.

    Returns:
        Computed :class:`GlueImagePinPolicy`.

    Raises:
        RequirementPreparationError: Any entry in ``direct_specs`` is invalid.
        ValueError: Bundled image pins conflict after canonicalization.

    """
    image_pins = runtime.python_packages
    direct_names = frozenset(
        canonicalize_name(requirement.name)
        for spec in direct_specs
        if (requirement := parse_requirement(spec)) is not None
    )
    constraint_pins = {
        name: version
        for name, version in image_pins.items()
        if canonicalize_name(name) not in direct_names
    }
    return GlueImagePinPolicy(
        constraint_pins=constraint_pins,
        omit_pins=_canonicalize_omit_pins(image_pins),
    )
