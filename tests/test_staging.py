"""Host pip.conf snapshotting and container workspace staging tests."""

from __future__ import annotations

from configparser import ConfigParser
from os import devnull, environ, mkfifo
from stat import S_IMODE, S_IRUSR, S_IWUSR, S_IXUSR
from tarfile import open as tarfile_open
from typing import TYPE_CHECKING

import pytest

from aws_glue_toolkit.dependencies import DependencySpecError, PipError
from aws_glue_toolkit.pipconf import copy_pip_certs, prepare_pip_config
from aws_glue_toolkit.workspace import (
    DEPS_TAR_NAME,
    PIP_CONF_NAME,
    container_pip_workspace,
    private_temp_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

_WORK_MOUNT = "/tmp/gtk-pip-work"  # noqa: S108
_SRC_PREFIX = "/tmp/gtk-src"  # noqa: S108
_SKIPPED_KEYS = (
    "cache-dir",
    "config-file",
    "log",
    "prefix",
    "python",
    "root",
    "src",
    "target",
)


# --- Helpers ---


def _set_pip_env(
    monkeypatch: pytest.MonkeyPatch,
    conf_path: Path | str,
) -> None:
    for key in list(environ):
        if key.startswith("PIP_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf_path))


def _isolate_pip_conf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = tmp_path / "empty_pip.conf"
    _ = empty.write_text("", encoding="utf-8")
    _set_pip_env(monkeypatch, empty)


def _write_sample_pip_conf(
    tmp_path: Path,
    ca_file: Path,
    client_pem: Path,
) -> Path:
    conf = tmp_path / "pip.conf"
    lines = [
        "[global]",
        "index-url = https://example.com/simple",
        "timeout = 45",
        f"cert = {ca_file}",
        f"client-cert = {client_pem}",
        *(f"{key} = /host/{key}" for key in _SKIPPED_KEYS),
        "[install]",
        f"cert = {ca_file}",
    ]
    _ = conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return conf


def _assert_filtered_pip_conf(ini: str) -> None:
    parser = ConfigParser(interpolation=None)
    parser.read_string(ini)
    expected_ca = f"{_WORK_MOUNT}/certs/cert/0/corp.pem"
    assert parser["global"]["index-url"] == "https://example.com/simple"
    assert parser["global"]["timeout"] == "45"
    assert parser["global"]["cert"] == expected_ca
    assert parser["install"]["cert"] == expected_ca
    assert parser["global"]["client-cert"] == (
        f"{_WORK_MOUNT}/certs/client-cert/0/client.pem"
    )
    assert all(key not in parser["global"] for key in _SKIPPED_KEYS)


def _write_ca_fixtures(tmp_path: Path) -> tuple[Path, Path]:
    ca_file = tmp_path / "ca.pem"
    _ = ca_file.write_text("CA", encoding="utf-8")
    ca_dir = tmp_path / "ca_dir"
    ca_dir.mkdir()
    _ = (ca_dir / "root.pem").write_text("ROOT", encoding="utf-8")
    ca_dir.chmod(S_IRUSR | S_IXUSR)
    return ca_file, ca_dir


def _write_staging_fixtures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_pip_conf(tmp_path, monkeypatch)
    lib_dir = tmp_path / "shared"
    lib_dir.mkdir()
    _ = (lib_dir / "mod.py").write_text("X = 1\n", encoding="utf-8")
    mkfifo(lib_dir / "pipe")
    wheel = tmp_path / "pkg-1.0.0-py3-none-any.whl"
    _ = wheel.write_bytes(b"whl")


# --- pip.conf tests ---


def test_prepare_pip_config_filters_host_keys_and_stages_certs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ca_file = tmp_path / "corp.pem"
    _ = ca_file.write_text("PEM", encoding="utf-8")
    client_pem = tmp_path / "client.pem"
    _ = client_pem.write_text("CLIENT", encoding="utf-8")
    conf = _write_sample_pip_conf(tmp_path, ca_file, client_pem)
    _set_pip_env(monkeypatch, conf)

    ini, copies = prepare_pip_config(work_mount=_WORK_MOUNT)
    _assert_filtered_pip_conf(ini)
    assert len(copies) == 2


def test_prepare_pip_config_env_override_and_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_pip_env(monkeypatch, devnull)
    assert prepare_pip_config(work_mount=_WORK_MOUNT) == ("", [])

    empty_conf = tmp_path / "empty.conf"
    _ = empty_conf.write_text(
        "[global]\ncache-dir = /host/cache\n",
        encoding="utf-8",
    )
    _set_pip_env(monkeypatch, empty_conf)
    ini, _ = prepare_pip_config(work_mount=_WORK_MOUNT)
    assert "cache-dir" not in ini

    _set_pip_env(monkeypatch, devnull)
    monkeypatch.setenv("PIP_INDEX_URL", "https://codeartifact.example/simple")
    ini, copies = prepare_pip_config(work_mount=_WORK_MOUNT)
    assert copies == []
    assert "index-url = https://codeartifact.example/simple" in ini


def test_prepare_pip_config_rejects_bad_cert_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.conf"
    _ = missing.write_text(
        f"[global]\ncert = {tmp_path / 'nope.pem'}\n",
        encoding="utf-8",
    )
    _set_pip_env(monkeypatch, missing)
    with pytest.raises(PipError, match="pip cert path not found"):
        _ = prepare_pip_config(work_mount=_WORK_MOUNT)

    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()
    bad_client = tmp_path / "client.conf"
    _ = bad_client.write_text(
        f"[global]\nclient-cert = {cert_dir}\n",
        encoding="utf-8",
    )
    _set_pip_env(monkeypatch, bad_client)
    with pytest.raises(PipError, match="pip client-cert file not found"):
        _ = prepare_pip_config(work_mount=_WORK_MOUNT)


def test_copy_pip_certs_copies_file_and_readonly_dir(tmp_path: Path) -> None:
    ca_file, ca_dir = _write_ca_fixtures(tmp_path)
    try:
        work = tmp_path / "work"
        work.mkdir()
        pairs = [
            (ca_file, "certs/cert/0/ca.pem"),
            (ca_dir, "certs/cert/1/ca_dir"),
        ]
        copy_pip_certs(work, pairs)
        copied_dir = work / "certs" / "cert" / "1" / "ca_dir"
        assert (work / "certs" / "cert" / "0" / "ca.pem").read_text() == "CA"
        assert (copied_dir / "root.pem").read_text() == "ROOT"
        assert copied_dir.stat().st_mode & S_IWUSR
    finally:
        ca_dir.chmod(S_IRUSR | S_IWUSR | S_IXUSR)


# --- Workspace staging tests ---


def test_private_temp_dir_permissions() -> None:
    with private_temp_dir() as host_dir:
        assert S_IMODE(host_dir.stat().st_mode) == 0o700

    with private_temp_dir(container_writable=True) as work_dir:
        assert S_IMODE(work_dir.parent.stat().st_mode) == 0o700
        assert S_IMODE(work_dir.stat().st_mode) == 0o777

    with private_temp_dir(
        container_writable=True,
        subdir="wheels",
    ) as wheels_dir:
        assert S_IMODE(wheels_dir.parent.parent.stat().st_mode) == 0o700
        assert S_IMODE(wheels_dir.parent.stat().st_mode) == 0o755
        assert S_IMODE(wheels_dir.stat().st_mode) == 0o777


def test_container_pip_workspace_stages_archives_dirs_and_skips_fifo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_staging_fixtures(tmp_path, monkeypatch)
    specs = [
        "  ",
        "shared @ file:shared#egg=shared",
        "pkg @ file:pkg-1.0.0-py3-none-any.whl",
        "pandas>=2",
    ]
    with container_pip_workspace(
        specs,
        tmp_path,
        {"numpy": "2.4.4"},
        work_mount=_WORK_MOUNT,
        staged_src_prefix=_SRC_PREFIX,
    ) as staged:
        assert staged.has_deps_tar is True
        assert (staged.path / PIP_CONF_NAME).is_file()
        req = (staged.path / "requirements.in").read_text(encoding="utf-8")
        assert req == (
            f"shared @ file://{_SRC_PREFIX}/0#egg=shared\n"
            f"pkg @ file://{_WORK_MOUNT}/files/0/pkg-1.0.0-py3-none-any.whl\n"
            "pandas>=2\n"
        )
        with tarfile_open(staged.path / DEPS_TAR_NAME, "r") as archive:
            names = archive.getnames()
            assert "0/mod.py" in names
            assert "0/pipe" not in names


def test_container_pip_workspace_skips_tar_without_dir_deps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_pip_conf(tmp_path, monkeypatch)
    with container_pip_workspace(
        ["pandas>=2"],
        tmp_path,
        {},
        work_mount=_WORK_MOUNT,
        staged_src_prefix=_SRC_PREFIX,
    ) as staged:
        assert staged.has_deps_tar is False
        assert not (staged.path / DEPS_TAR_NAME).exists()


def test_container_pip_workspace_rejects_bad_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_pip_conf(tmp_path, monkeypatch)
    broken_dir = tmp_path / "broken"
    broken_dir.mkdir()
    (broken_dir / "dangling").symlink_to(tmp_path / "does-not-exist")
    with (
        pytest.raises(DependencySpecError, match="broken symlink"),
        container_pip_workspace(
            ["b @ file:broken"],
            tmp_path,
            {},
            work_mount=_WORK_MOUNT,
            staged_src_prefix=_SRC_PREFIX,
        ),
    ):
        pass

    cycle_dir = tmp_path / "cycle"
    cycle_dir.mkdir()
    (cycle_dir / "loop").symlink_to(cycle_dir)
    with (
        pytest.raises(DependencySpecError, match="symlink cycle"),
        container_pip_workspace(
            ["c @ file:cycle"],
            tmp_path,
            {},
            work_mount=_WORK_MOUNT,
            staged_src_prefix=_SRC_PREFIX,
        ),
    ):
        pass
