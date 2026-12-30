"""Ephemeral pip workspaces and local ``file:`` dependency staging.

Manages private temporary directories, local archive copies under ``files/``,
symlink validation, and ``deps.tar`` bundling for directory ``file:``
dependencies. Delegates host ``pip.conf`` snapshotting and certificate staging
to :mod:`aws_glue_toolkit.pipconf`.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from errno import ELOOP, ENOENT, ENOTDIR
from os import scandir
from pathlib import Path
from shutil import copyfile
from stat import S_ISDIR, S_IWUSR
from tarfile import open as tarfile_open
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from aws_glue_toolkit.dependencies import (
    DependencySpecError,
    resolve_file_dependency,
)
from aws_glue_toolkit.pipconf import (
    PIP_CONF_NAME,
    copy_pip_certs,
    prepare_pip_config,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence
    from tarfile import TarInfo

    from aws_glue_toolkit.dependencies import FileDependency

__all__ = [
    "DEPS_TAR_NAME",
    "PIP_CONF_NAME",
    "StagedWorkspace",
    "container_pip_workspace",
    "pip_workspace",
    "private_temp_dir",
]

DEPS_TAR_NAME = "deps.tar"


# --- Data ---


@dataclass(frozen=True, slots=True)
class StagedWorkspace:
    """Staged temporary directory prepared for a container pip invocation.

    Attributes:
        path: Host path to the temporary workspace directory.
        has_deps_tar: ``True`` when ``deps.tar`` was written for directory
            ``file:`` dependencies and must be extracted inside the container.

    """

    path: Path
    has_deps_tar: bool


@dataclass(frozen=True, slots=True)
class _MountPrefixes:
    """Container URL prefixes used when rewriting ``file:`` dependencies.

    Attributes:
        work_mount: Container mount path for the staged workspace directory.
        staged_src_prefix: Container directory where ``deps.tar`` extracts.

    """

    work_mount: str
    staged_src_prefix: str


# --- Local file: dependency staging ---


def _symlink_error_reason(err: OSError) -> str:
    """Classify a failed symlink ``stat()`` errno for diagnostics."""
    if err.errno == ELOOP:
        return "symlink cycle in dependency directory"
    if err.errno in {ENOENT, ENOTDIR}:
        return "broken symlink in dependency directory"
    return "unreadable symlink target in dependency directory"


def _stat_for_archive(
    path: Path,
    *,
    is_link: bool,
) -> tuple[int, tuple[int, int]]:
    """Follow symlinks with ``stat()``, raising clear errors on bad links."""
    try:
        info = path.stat()
    except OSError as err:
        if not is_link:
            raise
        try:
            target = str(path.readlink())
        except OSError:
            target = "<unreadable>"
        msg = f"{_symlink_error_reason(err)}: {path} -> {target}"
        raise DependencySpecError(msg) from err
    return info.st_mode, (info.st_dev, info.st_ino)


def _walk_dir_symlinks(
    directory: Path,
    ancestors: frozenset[tuple[int, int]],
) -> None:
    """Recursively reject broken symlinks and directory symlink cycles."""
    for entry in scandir(directory):
        path = Path(entry.path)
        mode, node_id = _stat_for_archive(path, is_link=entry.is_symlink())
        if not S_ISDIR(mode):
            continue
        if node_id in ancestors:
            target = str(path.readlink() if entry.is_symlink() else path)
            msg = f"symlink cycle in dependency directory: {path} -> {target}"
            raise DependencySpecError(msg)
        _walk_dir_symlinks(path, ancestors | {node_id})


def _validate_dir_symlinks(root: Path) -> None:
    """Ensure a local ``file:`` directory has no broken or cyclic symlinks."""
    info = root.stat()
    _walk_dir_symlinks(root, frozenset({(info.st_dev, info.st_ino)}))


def _tar_filter(info: TarInfo) -> TarInfo | None:
    """Mark regular files and dirs ``u+w``, keep hard links, skip specials."""
    if info.isdir() or info.isreg():
        info.mode |= S_IWUSR
        return info
    if info.islnk():
        return info
    return None


def _index_file_deps(
    deps: Sequence[FileDependency],
    *,
    is_dir: bool,
) -> dict[Path, int]:
    """Assign deterministic zero-based indices for unique dir or file deps."""
    paths = sorted(
        {dep.host_path for dep in deps if dep.host_path.is_dir() is is_dir},
        key=str,
    )
    return {path: idx for idx, path in enumerate(paths)}


def _rewrite_spec_for_container(
    spec: str,
    dep: FileDependency | None,
    dir_index: Mapping[Path, int],
    file_index: Mapping[Path, int],
    prefixes: _MountPrefixes,
) -> str:
    """Rewrite one non-blank spec to its staged container ``file://`` URL."""
    if dep is None:
        return spec.strip()
    if dep.host_path.is_dir():
        url = f"file://{prefixes.staged_src_prefix}/{dir_index[dep.host_path]}"
    else:
        idx = file_index[dep.host_path]
        url = f"file://{prefixes.work_mount}/files/{idx}/{dep.host_path.name}"
    return dep.replace_url(url)


def _rewrite_deps(
    specs: Sequence[str],
    project_dir: Path,
    prefixes: _MountPrefixes,
) -> tuple[tuple[str, ...], dict[Path, int], dict[Path, int]]:
    """Validate specs and assign staged indices for ``file:`` dependencies."""
    resolved_project = project_dir.resolve()
    parsed = [
        resolve_file_dependency(spec, resolved_project) for spec in specs
    ]
    file_deps = [dep for dep in parsed if dep is not None]
    dir_index = _index_file_deps(file_deps, is_dir=True)
    file_index = _index_file_deps(file_deps, is_dir=False)
    rewritten = tuple(
        _rewrite_spec_for_container(spec, dep, dir_index, file_index, prefixes)
        for spec, dep in zip(specs, parsed, strict=True)
        if dep is not None or spec.strip()
    )
    return rewritten, dir_index, file_index


def _stage_file_archives(
    work: Path,
    file_index: Mapping[Path, int],
) -> None:
    """Copy local archive ``file:`` dependencies under ``work/files/``."""
    for path, idx in file_index.items():
        dest = work / "files" / str(idx)
        dest.mkdir(parents=True)
        _ = copyfile(path, dest / path.name)


def _write_deps_tar(work: Path, dir_index: Mapping[Path, int]) -> None:
    """Validate symlinks and bundle local directory deps into ``deps.tar``."""
    for path in dir_index:
        _validate_dir_symlinks(path)
    with tarfile_open(work / DEPS_TAR_NAME, "w", dereference=True) as archive:
        for path, idx in dir_index.items():
            archive.add(path, arcname=str(idx), filter=_tar_filter)


# --- Temp directories & workspaces ---


def _prepare_temp_target(
    root: Path,
    *,
    container_writable: bool,
    subdir: str | None,
) -> Path:
    """Create the yielded directory inside a private ``0o700`` ``root``."""
    root.chmod(0o700)
    if not container_writable:
        target = root if subdir is None else root / subdir
        target.mkdir(exist_ok=True)
        return target
    parent = root if subdir is None else root / "staging"
    if subdir is not None:
        parent.mkdir()
        parent.chmod(0o755)
    target = parent / ("work" if subdir is None else subdir)
    target.mkdir()
    target.chmod(0o777)
    return target


@contextmanager
def private_temp_dir(
    *,
    container_writable: bool = False,
    subdir: str | None = None,
) -> Generator[Path, None, None]:
    """Create a private ``0o700`` temp directory and optional staging subdir.

    When ``container_writable`` is ``True``, yields an inner bind-mountable
    directory inside the private root: ``root / "work"`` (``0o777``) when
    ``subdir`` is ``None``, or ``root / "staging" / subdir`` with ``staging``
    at ``0o755`` and ``subdir`` at ``0o777``.

    Args:
        container_writable: Relax inner directory permissions for container
            access while keeping the outer temp root at ``0o700``.
        subdir: Optional subdirectory name created inside the staging dir.

    Yields:
        Path to the temporary root (or ``root / subdir``) for host-only use,
        or the inner container-mountable directory when ``container_writable``
        is ``True``.

    """
    with TemporaryDirectory() as tmp:
        yield _prepare_temp_target(
            Path(tmp),
            container_writable=container_writable,
            subdir=subdir,
        )


@contextmanager
def pip_workspace(
    requirement_specs: Sequence[str],
    constraint_pins: Mapping[str, str],
    *,
    container_writable: bool = False,
) -> Generator[Path, None, None]:
    """Stage ``requirements.in`` and ``constraints.txt`` in a temp directory.

    Args:
        requirement_specs: Rewritten PEP 508 specs written to
            ``requirements.in``.
        constraint_pins: Package version constraints written to
            ``constraints.txt``.
        container_writable: Relax permissions for non-root container access.

    Yields:
        Host path to the staged workspace directory.

    """
    with private_temp_dir(container_writable=container_writable) as work:
        req_text = "\n".join(requirement_specs)
        constraint_text = "\n".join(
            f"{name}=={version}" for name, version in constraint_pins.items()
        )
        _ = (work / "requirements.in").write_text(
            f"{req_text}\n" if req_text else "",
            encoding="utf-8",
        )
        _ = (work / "constraints.txt").write_text(
            f"{constraint_text}\n" if constraint_text else "",
            encoding="utf-8",
        )
        yield work


@contextmanager
def container_pip_workspace(
    specs: Sequence[str],
    project_dir: Path,
    constraint_pins: Mapping[str, str],
    *,
    work_mount: str,
    staged_src_prefix: str,
) -> Generator[StagedWorkspace, None, None]:
    """Stage a self-contained workspace bundle for container ``pip``.

    Writes ``requirements.in``, ``constraints.txt``, ``pip.conf``, local
    archive copies under ``files/``, and ``deps.tar`` for directory
    dependencies.

    Args:
        specs: Raw PEP 508 dependency strings for the job.
        project_dir: Job root directory for resolving relative ``file:`` URLs.
        constraint_pins: Package version constraints written to
            ``constraints.txt``.
        work_mount: Container mount path for the staged workspace directory.
        staged_src_prefix: Container directory where ``deps.tar`` extracts.

    Yields:
        :class:`StagedWorkspace` describing the staged host directory.

    Raises:
        PipError: Host pip configuration could not be loaded or parsed, or a
            ``cert`` / ``client-cert`` path failed validation or copying.
        DependencySpecError: Any dependency spec could not be prepared.

    """
    pip_config_ini, cert_copies = prepare_pip_config(work_mount=work_mount)
    rewritten, dir_index, file_index = _rewrite_deps(
        specs,
        project_dir,
        _MountPrefixes(
            work_mount=work_mount,
            staged_src_prefix=staged_src_prefix,
        ),
    )
    with pip_workspace(
        rewritten,
        constraint_pins,
        container_writable=True,
    ) as work:
        _ = (work / PIP_CONF_NAME).write_text(pip_config_ini, encoding="utf-8")
        copy_pip_certs(work, cert_copies)
        _stage_file_archives(work, file_index)
        if dir_index:
            _write_deps_tar(work, dir_index)
        yield StagedWorkspace(path=work, has_deps_tar=bool(dir_index))
