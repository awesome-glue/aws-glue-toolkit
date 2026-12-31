"""Integrity checks for bundled AWS Glue runtime JSON manifests."""

from __future__ import annotations

from importlib.resources import files
from json import loads
from typing import TYPE_CHECKING, cast

from packaging.utils import canonicalize_name

from aws_glue_toolkit.config import load_pyproject
from aws_glue_toolkit.dependencies import glue_image_pin_policy

if TYPE_CHECKING:
    from pathlib import Path


def _bundled_versions() -> list[str]:
    versions_dir = files("aws_glue_toolkit").joinpath("versions")
    return sorted(
        entry.name.removeprefix("glue-").removesuffix(".json")
        for entry in versions_dir.iterdir()
        if entry.name.startswith("glue-") and entry.name.endswith(".json")
    )


def _write_minimal_job(tmp_path: Path, glue_version: str) -> Path:
    source_dir = tmp_path / "src"
    source_dir.mkdir(exist_ok=True)
    _ = (source_dir / "__main__.py").write_text("pass\n", encoding="utf-8")
    toml = (
        '[project]\nname = "demo"\n\n'
        "[tool.aws-glue-toolkit]\n"
        f'glue-version = "{glue_version}"\n'
        'source = "src"\n'
        'script = "__main__.py"\n'
    )
    _ = (tmp_path / "pyproject.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def _assert_manifest_valid(tmp_path: Path, version: str) -> None:
    raw = files("aws_glue_toolkit").joinpath(
        "versions",
        f"glue-{version}.json",
    )
    data = cast("dict[str, object]", loads(raw.read_text(encoding="utf-8")))
    assert data["glue_version"] == version
    runtime = load_pyproject(_write_minimal_job(tmp_path, version)).runtime
    assert runtime.default_worker_arch in runtime.supported_worker_arches
    assert runtime.docker_image.startswith("public.ecr.aws/glue/")
    major, minor = runtime.glibc.split(".")
    assert major.isdigit()
    assert minor.isdigit()
    policy = glue_image_pin_policy(runtime, ())
    assert len(policy.omit_pins) == len(runtime.python_packages)
    assert all(key == str(canonicalize_name(key)) for key in policy.omit_pins)


def test_bundled_runtime_manifests_are_valid(tmp_path: Path) -> None:
    versions = _bundled_versions()
    assert {"5.0", "5.1", "6.0"}.issubset(versions)
    for version in versions:
        _assert_manifest_valid(tmp_path, version)
