# CLI & Exit Codes

Full command syntax, options, argument-forwarding rules, and process exit codes for `gtk`.

```text
gtk build [JOB-DIR] [--mode host|container] [--worker-arch x86_64|arm64]
gtk run   [JOB-DIR] [--worker-arch x86_64|arm64] [job args...]
gtk test  [JOB-DIR] [--worker-arch x86_64|arm64] [pytest args...]
```

`JOB-DIR` defaults to `.` and must contain `pyproject.toml`. Run `gtk COMMAND --help` for built-in CLI help.

## `gtk build`

Builds `{name}-{version}.dependencies.zip` and `{name}-{version}.gluewheels.zip` directly under `JOB-DIR`. See [Build & Deploy](build-and-deploy.md) for wheel checks and zip layouts.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--mode host\|container` | `host` | Run `pip` on your host, or inside the target-architecture Glue image (requires Docker) |
| `--worker-arch x86_64\|arm64` | `pyproject.toml` `worker-arch` | Override target Glue worker CPU architecture (`arm64` supported on Glue `6.0`) |

Prints `Wrote <worker-arch> zip files to <abs-project-dir>.` (resolved path) on success and omits any wheel whose canonicalized name and exact version match the target Glue release.

## `gtk run`

Runs your entry script with `spark-submit` inside the matching AWS Glue Docker image. See [Test & Run](test-and-run.md) for the local workflow.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--worker-arch x86_64\|arm64` | Host native arch | Force Docker `--platform linux/amd64` (`x86_64`) or `linux/arm64` (`arm64`) |
| `job args...` | *(none)* | Extra tokens (including `-` / `--` flags) passed to your script for `getResolvedOptions` |

`gtk` adds `--JOB_NAME <project.name>` unless you pass `--JOB_NAME` or `--JOB_NAME=...` yourself. Container output streams unchanged; when `--worker-arch` is omitted on a host whose architecture differs from `pyproject.toml`'s `worker-arch`, `gtk` writes a one-line `Note:` to `stderr` before launching Docker.

## `gtk test`

Runs `python3 -m pytest` inside the matching AWS Glue Docker image. See [Test & Run](test-and-run.md) for `PYTHONPATH` and test targeting.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--worker-arch x86_64\|arm64` | Host native arch | Force Docker `--platform linux/amd64` (`x86_64`) or `linux/arm64` (`arm64`) |
| `pytest args...` | *(configured `tests` dir)* | Extra tokens (including `-` / `--` flags) forwarded to `pytest` |

If `pytest args` is empty or starts with `-`, `gtk` prepends your configured `tests` directory. If it starts with a path, that path replaces `tests` (the configured `tests` directory must still exist). `gtk` also passes `-o cache_dir=/tmp/gtk-pytest-cache` to avoid writing `.pytest_cache` on the host. Container output streams unchanged; when `--worker-arch` is omitted on a host whose architecture differs from `pyproject.toml`'s `worker-arch`, `gtk` writes a one-line `Note:` to `stderr` before launching Docker.

!!! tip "Where to put flags"
    `--mode` (on `build`) and `--worker-arch` (on `build`, `run`, and `test`) work before or after `JOB-DIR`. All other extra tokens on `run` and `test` — even flags starting with `-` — are forwarded directly to your script or `pytest` (use `--` if your script itself accepts `--worker-arch`).

## Exit codes

Failure codes follow the BSD `sysexits.h` convention (`64`–`78`):

| Code | Meaning | Commands | Typical cause |
| --- | --- | --- | --- |
| `0` | Success | All | Command finished cleanly |
| `1` | Unhandled / child / CLI parse | All | Unexpected error, job / `pytest` exited `1`, or invalid `--worker-arch` literal rejected by `cyclopts` |
| `65` | Dependency / pip error | `build`, `run`, `test` | `pip` failed, unreadable `pip.conf`, incompatible wheel tag, or container setup failure (including captured signal exits in `build --mode container`) |
| `66` | Missing input | `build`, `run`, `test` | `pyproject.toml` is missing or unreadable |
| `69` | Docker unavailable | `build --mode container`, `run`, `test` | `docker` not in `PATH`, launch failure, or Docker exit `125`–`127` before container setup starts (no `status.json`) |
| `70` | Host packaging error | `build` | Zip write or host packaging error |
| `78` | Config / spec error | `build`, `run`, `test` | Bad TOML, missing field, wrong field type, conflicting `glue-version` / deprecated `glue_version`, unsupported `glue-version`, unsupported `worker-arch` for `glue-version`, missing `source`/`script`/`tests`, path escaping `project_dir` (`run`/`test`), editable install, invalid PEP 508 spec, missing `file:` path, invalid `#subdirectory=`, or broken/cyclic symlinks in `file:` directories |

### How container exits pass through (`run` and `test`)

- **Signals (`>= 128`)** pass through directly (for example, `130` for Ctrl-C, or `132`/`139` on QEMU `SIGILL`/`SIGSEGV` crashes). On `build --mode container` (captured output), signal exits map to `65` instead of `69`.
- **Docker CLI failures (`125`–`127`)** map to `69` when `container.py` never wrote `status.json` (for example, Docker daemon error or an image missing `python3`). Setup failures (`tar` / `pip`) returning `126` or `127` record `phase: "setup"` and map to `65`, while job / `pytest` exits of `126` or `127` record `phase: "target"` and pass through unchanged. When a cross-architecture `--platform` run fails on a recognized host, `gtk` appends a hint about QEMU emulation (or Rosetta on Apple Silicon for `linux/amd64`) or using a matching host.
- **Dependency install failures** map to `65`, so you can tell them apart from failing tests (`1`).
- **Job or `pytest` exits** pass through unchanged once setup succeeds (for example, `pytest` `1` = test failure, `5` = no tests collected).
