"""Wheel portability, tag, metadata, and pin-partitioning tests."""

from __future__ import annotations

from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

from aws_glue_toolkit.config import GlueCoreEngines, GlueRuntimeMetadata
from aws_glue_toolkit.dependencies import PipError
from aws_glue_toolkit.wheels import (
    ResolvedPackage,
    check_resolved_requires_python,
    compatible_pip_platforms,
    missing_wheel_pins,
    partition_pinned_wheels,
    validate_wheels,
)

if TYPE_CHECKING:
    from pathlib import Path

    from aws_glue_toolkit.config import WorkerArch


# --- Helpers ---


def _runtime(
    *,
    python: str = "3.11",
    glibc: str = "2.34",
    arches: tuple[WorkerArch, ...] = ("x86_64",),
) -> GlueRuntimeMetadata:
    is_glue_6 = python == "3.13"
    return GlueRuntimeMetadata(
        glue_version="6.0" if is_glue_6 else "5.1",
        core_engines=GlueCoreEngines(
            spark="4.1.1" if is_glue_6 else "3.5.6",
            python=python,
            scala="2.13.17" if is_glue_6 else "2.12.18",
        ),
        default_worker_arch="x86_64",
        supported_worker_arches=arches,
        glibc=glibc,
        python_packages={},
        docker_image=(
            "public.ecr.aws/glue/aws-glue-libs:6.0"
            if is_glue_6
            else "public.ecr.aws/glue/aws-glue-libs:5.1"
        ),
    )


def _write_wheel(
    directory: Path,
    filename: str,
    *,
    requires_python: str | None = None,
    include_metadata: bool = True,
) -> Path:
    path = directory / filename
    parts = filename.split("-")
    dist = f"{parts[0]}-{parts[1]}.dist-info"
    meta = f"Metadata-Version: 2.1\nName: {parts[0]}\nVersion: {parts[1]}\n"
    if requires_python is not None:
        meta += f"Requires-Python: {requires_python}\n"
    with ZipFile(path, "w") as archive:
        if include_metadata:
            archive.writestr(f"{dist}/METADATA", meta)
    return path


# --- Tests ---


def test_compatible_pip_platforms_x86_and_arm() -> None:
    x86 = compatible_pip_platforms("x86_64", "2.18")
    assert x86 == (
        "manylinux_2_18_x86_64",
        "manylinux_2_17_x86_64",
        "manylinux2014_x86_64",
        "manylinux2010_x86_64",
        "manylinux1_x86_64",
    )
    arm = compatible_pip_platforms("aarch64", "2.18")
    assert arm == (
        "manylinux_2_18_aarch64",
        "manylinux_2_17_aarch64",
        "manylinux2014_aarch64",
    )


def test_check_resolved_requires_python() -> None:
    check_resolved_requires_python(
        [
            ResolvedPackage("ok", "1.0", ">=3.11"),
            ResolvedPackage("empty", "1.0", ""),
            ResolvedPackage("none", "1.0", None),
            ResolvedPackage("bad-spec", "1.0", "not-a-spec"),
        ],
        "3.11",
    )
    with pytest.raises(PipError, match=r"Requires-Python: >=3\.12"):
        check_resolved_requires_python(
            [ResolvedPackage("too-new", "2.0", ">=3.12")],
            "3.11",
        )


def test_validate_wheels_accepts_portable_and_container_linux(
    tmp_path: Path,
) -> None:
    _ = _write_wheel(tmp_path, "pure-1.0.0-py3-none-any.whl")
    _ = _write_wheel(
        tmp_path,
        "abi3pkg-1.0.0-cp38-abi3-manylinux2014_x86_64.whl",
    )
    _ = _write_wheel(
        tmp_path,
        "glibc34-1.0.0-cp311-cp311-manylinux_2_34_x86_64.whl",
    )
    _ = _write_wheel(tmp_path, "native-1.0.0-cp311-cp311-linux_x86_64.whl")

    with pytest.raises(PipError, match="linux_x86_64"):
        validate_wheels(
            tmp_path,
            _runtime(python="3.11"),
            "x86_64",
            container_mode=False,
        )
    validate_wheels(
        tmp_path,
        _runtime(python="3.11"),
        "x86_64",
        container_mode=True,
    )


def test_validate_wheels_accepts_glue_6_arm64(tmp_path: Path) -> None:
    _ = _write_wheel(
        tmp_path,
        "graviton-1.0.0-cp313-cp313-manylinux_2_34_aarch64.whl",
        requires_python=">=3.12",
    )
    validate_wheels(
        tmp_path,
        _runtime(python="3.13", arches=("x86_64", "arm64")),
        "arm64",
        container_mode=False,
    )


@pytest.mark.parametrize(
    ("wheel_name", "match"),
    [
        ("mac-1.0.0-cp311-cp311-macosx_14_0_arm64.whl", "macosx_14_0_arm64"),
        ("newglibc-1.0.0-cp311-cp311-manylinux_2_35_x86_64.whl", "glibc"),
        ("wrongarch-1.0.0-cp311-cp311-manylinux_2_17_aarch64.whl", "aarch64"),
        ("wrongpy-1.0.0-cp313-cp313-manylinux_2_17_x86_64.whl", "cp313-cp313"),
    ],
)
def test_validate_wheels_rejects_incompatible_tags(
    tmp_path: Path,
    wheel_name: str,
    match: str,
) -> None:
    _ = _write_wheel(tmp_path, wheel_name)
    with pytest.raises(PipError, match=match):
        validate_wheels(
            tmp_path,
            _runtime(python="3.11"),
            "x86_64",
            container_mode=False,
        )


@pytest.mark.parametrize(
    ("filename", "content", "match"),
    [
        ("stray.txt", b"hi", "non-wheel"),
        ("badname.whl", b"", "invalid wheel filename"),
        ("corrupt-1.0.0-py3-none-any.whl", b"not a zip", "read metadata"),
    ],
)
def test_validate_wheels_rejects_bad_artifacts(
    tmp_path: Path,
    filename: str,
    content: bytes,
    match: str,
) -> None:
    _ = (tmp_path / filename).write_bytes(content)
    with pytest.raises(PipError, match=match):
        validate_wheels(tmp_path, _runtime(), "x86_64", container_mode=False)


def test_validate_wheels_rejects_missing_metadata(tmp_path: Path) -> None:
    _ = _write_wheel(
        tmp_path,
        "nometa-1.0.0-py3-none-any.whl",
        include_metadata=False,
    )
    with pytest.raises(PipError, match="METADATA"):
        validate_wheels(tmp_path, _runtime(), "x86_64", container_mode=False)


def test_validate_wheels_requires_python_metadata(tmp_path: Path) -> None:
    _ = _write_wheel(
        tmp_path,
        "ignored-1.0.0-py3-none-any.whl",
        requires_python="not-a-spec",
    )
    validate_wheels(tmp_path, _runtime(), "x86_64", container_mode=False)

    _ = _write_wheel(
        tmp_path,
        "newpy-1.0.0-py3-none-any.whl",
        requires_python=">=3.12",
    )
    with pytest.raises(PipError, match=r"Requires-Python: >=3\.12"):
        validate_wheels(tmp_path, _runtime(), "x86_64", container_mode=False)


def test_missing_wheel_pins_and_partition(tmp_path: Path) -> None:
    pinned = _write_wheel(tmp_path, "My_Pkg-1.2.3-py3-none-any.whl")
    _ = _write_wheel(tmp_path, "extra-2.0.0-py3-none-any.whl")
    missing = missing_wheel_pins(
        [
            ResolvedPackage("my-pkg", "1.2.3"),
            ResolvedPackage("other", "0.1.0"),
        ],
        tmp_path,
    )
    assert missing == ["other==0.1.0"]

    to_remove, kept = partition_pinned_wheels(tmp_path, {"my-pkg": "1.2.3"})
    assert to_remove == [pinned]
    assert kept == {"extra": "2.0.0"}
