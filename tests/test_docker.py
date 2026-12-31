"""Docker tests against official AWS Glue images.

Skipped by default; run with ``just test -m docker`` (or set
``GLUE_VERSION=6.0`` to target a single release).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from subprocess import run as subprocess_run
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

if TYPE_CHECKING:
    from collections.abc import Sequence

# --- Fixtures & helpers ---

_MINI_BACKEND = """\
from pathlib import Path
import tomllib
from zipfile import ZipFile

def build_wheel(
    wheel_directory,
    config_settings=None,
    metadata_directory=None,
):
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    name = data["project"]["name"]
    version = data["project"]["version"]
    fname = f"{name}-{version}-py3-none-any.whl"
    dist = f"{name}-{version}.dist-info"
    meta = f"Metadata-Version: 2.1\\nName: {name}\\nVersion: {version}\\n"
    whl = "Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"
    with ZipFile(Path(wheel_directory) / fname, "w") as zf:
        zf.writestr(f"{name}.py", "TAG = 'ok'\\n")
        zf.writestr(f"{dist}/METADATA", meta)
        zf.writestr(f"{dist}/WHEEL", whl)
        zf.writestr(f"{dist}/RECORD", "")
    return fname
"""


def _target_glue_versions() -> tuple[str, ...]:
    configured = os.environ.get("GLUE_VERSION")
    return (configured,) if configured else ("5.1", "6.0")


def _write_local_pkg(lib_dir: Path) -> None:
    lib_dir.mkdir(parents=True)
    toml = """\
[build-system]
requires = []
build-backend = "mini_backend"
backend-path = ["."]

[project]
name = "localpkg"
version = "0.1.0"
"""
    _ = (lib_dir / "pyproject.toml").write_text(toml, encoding="utf-8")
    _ = (lib_dir / "mini_backend.py").write_text(
        _MINI_BACKEND,
        encoding="utf-8",
    )


def _write_job_sources(job_dir: Path, glue_version: str) -> None:
    (job_dir / "src").mkdir(parents=True)
    (job_dir / "tests").mkdir(parents=True)
    toml = f"""\
[project]
name = "glue-test-job"
version = "0.1.0"
dependencies = []

[tool.aws-glue-toolkit]
glue-version = "{glue_version}"
source = "src"
script = "__main__.py"
tests = "tests"
dependencies = ["localpkg @ file:../localpkg"]
"""
    helpers = """\
import localpkg

def normalize(value: str) -> str:
    return f"{value.strip().lower()}:{localpkg.TAG}"
"""
    entry = """\
import sys
from awsglue.utils import getResolvedOptions
from helpers import normalize

args = getResolvedOptions(sys.argv, ["JOB_NAME"])
print(normalize(args["JOB_NAME"]))
"""
    _ = (job_dir / "pyproject.toml").write_text(toml, encoding="utf-8")
    _ = (job_dir / "src" / "helpers.py").write_text(helpers, encoding="utf-8")
    _ = (job_dir / "src" / "__main__.py").write_text(entry, encoding="utf-8")


def _write_job_tests(job_dir: Path) -> None:
    passing = """\
from helpers import normalize

def test_normalize() -> None:
    assert normalize("  Glue  ") == "glue:ok"
"""
    failing = "def test_intentional_failure() -> None:\n    assert False\n"
    _ = (job_dir / "tests" / "test_helpers.py").write_text(
        passing,
        encoding="utf-8",
    )
    _ = (job_dir / "tests" / "failing_case.py").write_text(
        failing,
        encoding="utf-8",
    )


def _create_glue_job(tmp_path: Path, glue_version: str) -> Path:
    _write_local_pkg(tmp_path / "localpkg")
    job_dir = tmp_path / "job"
    _write_job_sources(job_dir, glue_version)
    _write_job_tests(job_dir)
    return job_dir


def _run_gtk(args: Sequence[str]) -> tuple[int, str, str]:
    gtk = Path(sys.executable).parent / "gtk"
    result = subprocess_run(  # noqa: S603
        [str(gtk), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


# --- Tests ---


@pytest.mark.docker
@pytest.mark.parametrize("glue_version", _target_glue_versions())
def test_gtk_lifecycle_in_glue_image(
    tmp_path: Path,
    glue_version: str,
) -> None:
    job = _create_glue_job(tmp_path, glue_version)

    code, _, stderr = _run_gtk(
        ["test", str(job), "--worker-arch", "x86_64"],
    )
    assert code == 0, stderr

    fail_code, _, _ = _run_gtk(
        ["test", str(job), "--worker-arch", "x86_64", "tests/failing_case.py"],
    )
    assert fail_code == 1

    run_code, stdout, stderr = _run_gtk(
        ["run", str(job), "--worker-arch", "x86_64"],
    )
    assert run_code == 0, stderr
    assert "glue-test-job:ok" in stdout

    build_code, _, stderr = _run_gtk(
        ["build", str(job), "--mode", "container", "--worker-arch", "x86_64"],
    )
    assert build_code == 0, stderr
    with ZipFile(job / "glue-test-job-0.1.0.dependencies.zip") as deps_zip:
        assert deps_zip.namelist() == ["helpers.py"]
    with ZipFile(job / "glue-test-job-0.1.0.gluewheels.zip") as wheels_zip:
        reqs = wheels_zip.read("wheels/requirements.txt").decode("utf-8")
        assert reqs == "localpkg==0.1.0\n"
