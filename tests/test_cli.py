"""Offline end-to-end behavior tests for the ``gtk`` CLI.

Uses a zero-dependency in-tree PEP 517 backend (``mini_backend``) and a local
``no-index`` / ``find-links`` wheelhouse so real ``pip`` builds sdists and
local ``file:`` dependencies without network access or mocks.
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from subprocess import run as subprocess_run
from tarfile import TarInfo, open as tarfile_open
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

if TYPE_CHECKING:
    from tarfile import TarFile


# --- Fixtures & helpers ---

_MINI_BACKEND = """\
from pathlib import Path
import tomllib
from zipfile import ZipFile

def _meta(name: str, version: str) -> str:
    return f"Metadata-Version: 2.1\\nName: {name}\\nVersion: {version}\\n"

def _wheel_tag() -> str:
    return "Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"

def build_wheel(
    wheel_directory,
    config_settings=None,
    metadata_directory=None,
):
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    name = data["project"]["name"]
    version = data["project"]["version"]
    mod = name.replace("-", "_")
    fname = f"{mod}-{version}-py3-none-any.whl"
    dist = f"{mod}-{version}.dist-info"
    with ZipFile(Path(wheel_directory) / fname, "w") as zf:
        zf.writestr(f"{mod}.py", "OK = True\\n")
        zf.writestr(f"{dist}/METADATA", _meta(name, version))
        zf.writestr(f"{dist}/WHEEL", _wheel_tag())
        zf.writestr(f"{dist}/RECORD", "")
    return fname
"""


def _gtk_bin() -> Path:
    return Path(sys.executable).parent / "gtk"


def _write_wheel(
    dest: Path,
    name: str,
    version: str,
    *,
    requires_python: str | None = None,
) -> None:
    mod = name.replace("-", "_")
    dist = f"{mod}-{version}.dist-info"
    meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    if requires_python is not None:
        meta += f"Requires-Python: {requires_python}\n"
    wheel_info = (
        "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    with ZipFile(dest / f"{mod}-{version}-py3-none-any.whl", "w") as zf:
        zf.writestr(f"{mod}.py", "OK = True\n")
        zf.writestr(f"{dist}/METADATA", meta)
        zf.writestr(f"{dist}/WHEEL", wheel_info)
        zf.writestr(f"{dist}/RECORD", "")


def _pkg_pyproject(name: str, version: str) -> str:
    return (
        "[build-system]\n"
        "requires = []\n"
        'build-backend = "mini_backend"\n'
        'backend-path = ["."]\n\n'
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
    )


def _write_local_pkg(dest: Path, name: str, version: str) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    _ = (dest / "pyproject.toml").write_text(
        _pkg_pyproject(name, version),
        encoding="utf-8",
    )
    _ = (dest / "mini_backend.py").write_text(_MINI_BACKEND, encoding="utf-8")
    return dest


def _add_tar_bytes(tf: TarFile, name: str, text: str) -> None:
    data = text.encode("utf-8")
    info = TarInfo(name=name)
    info.size = len(data)
    tf.addfile(info, io.BytesIO(data))


def _write_sdist(dest: Path, name: str, version: str) -> None:
    prefix = f"{name}-{version}"
    with tarfile_open(dest / f"{prefix}.tar.gz", "w:gz") as tf:
        _add_tar_bytes(
            tf,
            f"{prefix}/pyproject.toml",
            _pkg_pyproject(name, version),
        )
        _add_tar_bytes(tf, f"{prefix}/mini_backend.py", _MINI_BACKEND)


@pytest.fixture(scope="module")
def offline_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    root = tmp_path_factory.mktemp("gtk_e2e")
    wheelhouse = root / "wheelhouse"
    wheelhouse.mkdir()
    _write_wheel(wheelhouse, "six", "1.17.0")
    _write_wheel(wheelhouse, "six", "1.16.0")
    _write_wheel(wheelhouse, "helperpkg", "1.0.0")
    _write_wheel(wheelhouse, "toonew", "1.0.0", requires_python=">=3.14")
    _write_sdist(wheelhouse, "sdistpkg", "0.1.0")
    _ = _write_local_pkg(root / "localpkg", "localpkg", "0.2.0")
    _ = _write_local_pkg(
        root / "monorepo" / "packages" / "subpkg",
        "subpkg",
        "0.3.0",
    )
    conf = root / "pip.conf"
    conf_lines = [
        "[global]",
        "no-index = true",
        f"find-links = {wheelhouse}",
        "disable-pip-version-check = true",
    ]
    _ = conf.write_text("\n".join(conf_lines) + "\n", encoding="utf-8")
    return {"root": str(root), "pip_conf": str(conf)}


def _run_gtk(
    *args: str,
    pip_conf: str,
) -> tuple[int, str, str]:
    env = {
        "HOME": str(Path(pip_conf).parent),
        "PATH": "",
        "PIP_CONFIG_FILE": pip_conf,
    }
    result = subprocess_run(  # noqa: S603
        [str(_gtk_bin()), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


def _create_job(
    job_dir: Path,
    *,
    project_deps: str = "[]",
    toolkit_deps: str = "[]",
    glue_version: str = "6.0",
    extra_toolkit: str = "",
) -> Path:
    src = job_dir / "src"
    src.mkdir(parents=True, exist_ok=True)
    _ = (src / "__main__.py").write_text("pass\n", encoding="utf-8")
    _ = (src / "helpers.py").write_text("VALUE = 1\n", encoding="utf-8")
    _ = (src / "notes.txt").write_text("ignored\n", encoding="utf-8")
    toml = (
        f'[project]\nname = "etl"\nversion = "1.2.3"\n'
        f"dependencies = {project_deps}\n\n"
        "[tool.aws-glue-toolkit]\n"
        f'glue-version = "{glue_version}"\n'
        'source = "src"\n'
        'script = "__main__.py"\n'
        f"dependencies = {toolkit_deps}\n"
        f"{extra_toolkit}"
    )
    _ = (job_dir / "pyproject.toml").write_text(toml, encoding="utf-8")
    return job_dir


# --- Tests ---


def test_build_happy_path_prunes_pins_builds_sdist_and_file_deps(
    offline_env: dict[str, str],
) -> None:
    root = Path(offline_env["root"])
    # Placed inside offline_env root so relative file:../ deps resolve.
    job = _create_job(
        root / "my glue job",
        project_deps='["six==1.17.0", "helperpkg==1.0.0", "sdistpkg==0.1.0"]',
        toolkit_deps=(
            '["localpkg @ file:../localpkg",'
            ' "subpkg @ file:../monorepo#subdirectory=packages/subpkg"]'
        ),
    )
    code, stdout, stderr = _run_gtk(
        "build",
        str(job),
        pip_conf=offline_env["pip_conf"],
    )
    assert code == 0, stderr
    assert "Wrote x86_64 zip files" in stdout
    with ZipFile(job / "etl-1.2.3.dependencies.zip") as deps_zip:
        assert deps_zip.namelist() == ["helpers.py"]
    with ZipFile(job / "etl-1.2.3.gluewheels.zip") as wheels_zip:
        reqs = wheels_zip.read("wheels/requirements.txt").decode("utf-8")
        assert reqs == (
            "helperpkg==1.0.0\n"
            "localpkg==0.2.0\n"
            "sdistpkg==0.1.0\n"
            "subpkg==0.3.0\n"
        )
        assert not any("six-" in name for name in wheels_zip.namelist())


def test_build_pin_override_and_legacy_deprecation_warning(
    tmp_path: Path,
    offline_env: dict[str, str],
) -> None:
    job = _create_job(tmp_path / "override", project_deps='["six==1.16.0"]')
    cfg = job / "pyproject.toml"
    _ = cfg.write_text(
        cfg.read_text(encoding="utf-8").replace(
            "glue-version",
            "glue_version",
        ),
        encoding="utf-8",
    )
    code, _, stderr = _run_gtk(
        "build",
        str(job),
        pip_conf=offline_env["pip_conf"],
    )
    assert code == 0, stderr
    assert "deprecated" in stderr
    with ZipFile(job / "etl-1.2.3.gluewheels.zip") as wheels_zip:
        reqs = wheels_zip.read("wheels/requirements.txt").decode("utf-8")
        assert reqs == "six==1.16.0\n"


def test_build_worker_arch_arm64(
    tmp_path: Path,
    offline_env: dict[str, str],
) -> None:
    pip_conf = offline_env["pip_conf"]
    job_6 = _create_job(
        tmp_path / "arm64_ok",
        project_deps='["six==1.17.0", "helperpkg==1.0.0"]',
    )
    code, stdout, stderr = _run_gtk(
        "build",
        str(job_6),
        "--worker-arch",
        "arm64",
        pip_conf=pip_conf,
    )
    assert code == 0, stderr
    assert "Wrote arm64 zip files" in stdout
    with ZipFile(job_6 / "etl-1.2.3.gluewheels.zip") as wheels_zip:
        reqs = wheels_zip.read("wheels/requirements.txt").decode("utf-8")
        assert reqs == "helperpkg==1.0.0\n"

    job_51 = _create_job(tmp_path / "arm64_bad", glue_version="5.1")
    code, _, stderr = _run_gtk(
        "build",
        str(job_51),
        "--worker-arch",
        "arm64",
        pip_conf=pip_conf,
    )
    assert code == 78
    assert "Glue 5.1" in stderr


def test_build_exit_66_missing_pyproject_and_78_bad_toml(
    tmp_path: Path,
    offline_env: dict[str, str],
) -> None:
    pip_conf = offline_env["pip_conf"]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _run_gtk("build", str(empty), pip_conf=pip_conf)[0] == 66

    bad_toml = tmp_path / "bad_toml"
    bad_toml.mkdir()
    _ = (bad_toml / "pyproject.toml").write_text("[broken", encoding="utf-8")
    assert _run_gtk("build", str(bad_toml), pip_conf=pip_conf)[0] == 78


@pytest.mark.parametrize(
    ("case", "match"),
    [
        (("6.0", 'glue_version = "5.1"\n', "[]"), "conflicting"),
        (("4.0", "", "[]"), r"4\.0"),
        (("5.1", 'worker-arch = "arm64"\n', "[]"), r"Glue 5\.1"),
        (("6.0", "", '["-e ./lib"]'), "editable"),
        (("6.0", "", '["x @ file:.#subdirectory=../out"]'), "escapes"),
    ],
    ids=[
        "conflicting-glue-version",
        "unsupported-glue-version",
        "unsupported-worker-arch",
        "editable-dep",
        "escaping-subdirectory",
    ],
)
def test_build_exit_78_config_and_spec_errors(
    tmp_path: Path,
    offline_env: dict[str, str],
    case: tuple[str, str, str],
    match: str,
) -> None:
    glue_ver, extra_toolkit, toolkit_deps = case
    job = _create_job(
        tmp_path / "bad_cfg",
        glue_version=glue_ver,
        toolkit_deps=toolkit_deps,
        extra_toolkit=extra_toolkit,
    )
    code, _, stderr = _run_gtk(
        "build",
        str(job),
        pip_conf=offline_env["pip_conf"],
    )
    assert code == 78
    assert re.search(match, stderr)


def test_build_exit_78_missing_layout(
    tmp_path: Path,
    offline_env: dict[str, str],
) -> None:
    pip_conf = offline_env["pip_conf"]
    no_src = _create_job(tmp_path / "no_src")
    for child in (no_src / "src").iterdir():
        child.unlink()
    (no_src / "src").rmdir()
    code, _, stderr = _run_gtk("build", str(no_src), pip_conf=pip_conf)
    assert code == 78
    assert "source directory not found" in stderr

    no_script = _create_job(tmp_path / "no_script")
    (no_script / "src" / "__main__.py").unlink()
    code, _, stderr = _run_gtk("build", str(no_script), pip_conf=pip_conf)
    assert code == 78
    assert "script not found" in stderr


def test_build_and_run_exit_65_and_69(
    tmp_path: Path,
    offline_env: dict[str, str],
) -> None:
    pip_conf = offline_env["pip_conf"]
    bad_py_job = _create_job(
        tmp_path / "bad_py",
        project_deps='["toonew==1.0.0"]',
    )
    code, _, stderr = _run_gtk("build", str(bad_py_job), pip_conf=pip_conf)
    assert code == 65
    lowered = stderr.lower()
    assert "requires-python" in lowered or "requires a different python" in (
        lowered
    )

    bad_conf = tmp_path / "bad.conf"
    _ = bad_conf.write_text("[broken\nnot valid ini", encoding="utf-8")
    bad_pip_job = _create_job(
        tmp_path / "bad_pip",
        project_deps='["six==1.17.0"]',
    )
    assert _run_gtk("run", str(bad_pip_job), pip_conf=str(bad_conf))[0] == 65

    no_docker_job = _create_job(tmp_path / "no_docker")
    code, _, stderr = _run_gtk("run", str(no_docker_job), pip_conf=pip_conf)
    assert code == 69
    assert "docker not found" in stderr
