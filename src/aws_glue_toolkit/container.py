"""Standalone container entrypoint for ``gtk build``, ``run``, and ``test``.

Mounted read-only into the AWS Glue Docker image with no package imports:

- ``entry WORK_DIR`` — reads ``manifest.json``, extracts ``deps.tar``, runs
  ``pip wheel`` or ``pip install`` (recording ``{"phase": "setup"}`` in
  ``status.json`` on failure), configures ``PYTHONPATH``, records
  ``{"phase": "target"}`` in ``status.json``, and runs the allowlisted target.
- ``spark SCRIPT [args...]`` — executes the Glue job script as ``__main__``
  and shuts down the Py4J driver JVM so ``spark-submit`` exits cleanly.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from subprocess import run as subprocess_run  # nosec B404
from traceback import print_exc
from typing import cast

_ENTRY_ARGC = 3
_SPARK_MIN_ARGC = 3
_USAGE_EXIT = 2
_CANNOT_INVOKE_EXIT = 126
_NOT_FOUND_EXIT = 127
_STATUS_NAME = "status.json"


def _exit_code(value: object) -> int:
    """Normalize ``SystemExit.code`` to an integer exit status."""
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    return 1


def _shutdown_driver_jvm(code: int) -> None:
    """Shut down the spark-submit driver JVM via the Py4J gateway."""
    port = os.environ.get("PYSPARK_GATEWAY_PORT")
    if port is None:
        return
    try:
        py4j = __import__(
            "py4j.java_gateway",
            fromlist=["GatewayParameters", "JavaGateway"],
        )
    except ImportError:
        return
    gateway = py4j.JavaGateway(
        gateway_parameters=py4j.GatewayParameters(
            port=int(port),
            auth_token=os.environ.get("PYSPARK_GATEWAY_SECRET"),
            auto_convert=True,
        ),
    )
    gateway.jvm.System.exit(code)


def _exec_script(script: str, args: list[str]) -> int:
    """Execute ``script`` as ``__main__`` and return an exit status."""
    sys.argv = [script, *args]
    script_dir = str(Path(script).resolve().parent)
    if sys.path[:1] != [script_dir]:
        sys.path.insert(0, script_dir)
    try:
        _ = runpy.run_path(script, run_name="__main__")
    except SystemExit as err:
        return _exit_code(err.code)
    except Exception:  # noqa: BLE001
        print_exc()
        return 1
    return 0


def _run_spark(argv: list[str]) -> None:
    """Run a Glue job script as ``__main__`` and terminate via ``os._exit``.

    Flushes stdio and shuts down the Py4J driver JVM before exiting so
    ``spark-submit`` terminates cleanly.
    """
    if len(argv) < _SPARK_MIN_ARGC:
        _ = sys.stderr.write("usage: container.py spark SCRIPT [args...]\n")
        _ = sys.stderr.flush()
        os._exit(_USAGE_EXIT)
    code = _exec_script(argv[2], argv[3:])
    _ = sys.stdout.flush()
    _ = sys.stderr.flush()
    _shutdown_driver_jvm(code)
    os._exit(code)


def _run_subprocess(cmd: list[str]) -> int:
    """Run one setup subprocess without a shell, mapping exec errors."""
    try:
        return subprocess_run(cmd, check=False, shell=False).returncode  # noqa: S603  # nosec B603
    except FileNotFoundError as err:
        _ = sys.stderr.write(f"{err}\n")
        return _NOT_FOUND_EXIT
    except OSError as err:
        _ = sys.stderr.write(f"{err}\n")
        return _CANNOT_INVOKE_EXIT


def _write_status(work_dir: Path, phase: str) -> None:
    """Record the execution phase (``setup`` or ``target``) in status JSON."""
    status = json.dumps({"phase": phase})
    _ = (work_dir / _STATUS_NAME).write_text(status, encoding="utf-8")


def _fail_setup(work_dir: Path, code: int) -> int:
    """Record a setup failure in ``status.json`` and return ``code``."""
    _write_status(work_dir, "setup")
    return code


def _pip_argv(manifest: dict[str, object], requirements: str) -> list[str]:
    """Build ``python3 -m pip`` argv for ``wheel`` or ``install`` mode."""
    constraints = str(manifest["constraints"])
    if manifest.get("mode") == "wheels":
        return [
            "python3",
            "-m",
            "pip",
            "wheel",
            "--requirement",
            requirements,
            "--constraint",
            constraints,
            "--wheel-dir",
            str(manifest["wheels_dir"]),
            "--no-cache-dir",
        ]
    return [
        "python3",
        "-m",
        "pip",
        "install",
        "--target",
        str(manifest["python_target_dir"]),
        "--requirement",
        requirements,
        "--constraint",
        constraints,
        "--quiet",
    ]


def _install_or_build_deps(
    work_dir: Path,
    manifest: dict[str, object],
) -> int:
    """Extract ``deps.tar`` and run ``pip wheel`` or ``pip install``."""
    pip_conf = manifest.get("pip_conf")
    if isinstance(pip_conf, str):
        os.environ["PIP_CONFIG_FILE"] = pip_conf
    deps_tar = manifest.get("deps_tar")
    if isinstance(deps_tar, str):
        staged_dir = str(manifest["staged_src_dir"])
        Path(staged_dir).mkdir(parents=True, exist_ok=True)
        rc = _run_subprocess(["tar", "-xf", deps_tar, "-C", staged_dir])
        if rc != 0:
            return _fail_setup(work_dir, rc)
    requirements = manifest.get("requirements")
    if not isinstance(requirements, str):
        return 0
    rc = _run_subprocess(_pip_argv(manifest, requirements))
    return _fail_setup(work_dir, rc) if rc != 0 else 0


def _configure_pythonpath(manifest: dict[str, object]) -> None:
    """Prepend ``manifest['pythonpath']`` entries to ``PYTHONPATH``."""
    raw_paths = manifest.get("pythonpath")
    if isinstance(raw_paths, list) and raw_paths:
        existing = os.environ.get("PYTHONPATH", "")
        items = [str(p) for p in cast("list[object]", raw_paths)]
        parts = [*items, *([existing] if existing else [])]
        os.environ["PYTHONPATH"] = ":".join(parts)


def _exec_target(work_dir: Path, manifest: dict[str, object]) -> int:
    """Set ``PYTHONPATH`` from ``manifest`` and run the allowlisted target."""
    _configure_pythonpath(manifest)
    raw_exec = manifest["exec"]
    if not isinstance(raw_exec, list) or not raw_exec:
        _ = sys.stderr.write("manifest.json missing non-empty 'exec' list\n")
        return _USAGE_EXIT
    exec_cmd = [str(token) for token in cast("list[object]", raw_exec)]
    allowed = {"spark-submit": "spark-submit", "python3": "python3"}
    binary = allowed.get(exec_cmd[0])
    if binary is None:
        _ = sys.stderr.write(f"unsupported exec target: {exec_cmd[0]}\n")
        return _USAGE_EXIT
    _write_status(work_dir, "target")
    return _run_subprocess([binary, *exec_cmd[1:]])


def _run_entry(argv: list[str]) -> int:
    """Execute ``entry WORK_DIR`` according to ``manifest.json``."""
    if len(argv) != _ENTRY_ARGC:
        _ = sys.stderr.write("usage: container.py entry WORK_DIR\n")
        return _USAGE_EXIT
    work_dir = Path(argv[2])
    manifest: dict[str, object] = json.loads(
        (work_dir / "manifest.json").read_text(encoding="utf-8"),
    )
    rc = _install_or_build_deps(work_dir, manifest)
    if rc != 0 or manifest.get("mode") == "wheels":
        return rc
    return _exec_target(work_dir, manifest)


def main() -> None:
    """Dispatch to ``entry`` or ``spark`` mode."""
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "spark":
        _run_spark(sys.argv)
    if mode == "entry":
        raise SystemExit(_run_entry(sys.argv))
    _ = sys.stderr.write("usage: container.py {entry|spark} ...\n")
    raise SystemExit(_USAGE_EXIT)


if __name__ == "__main__":
    main()
