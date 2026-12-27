# CLI & Exit Codes

Full command syntax, options, argument-forwarding rules, and process exit codes for `gtk`.

```text
gtk build [JOB-DIR] [--mode host|container]
gtk run   [JOB-DIR] [--platform native|worker] [job args...]
gtk test  [JOB-DIR] [--platform native|worker] [pytest args...]
```

`JOB-DIR` defaults to `.` and must contain `pyproject.toml`. Run `gtk COMMAND --help` for built-in CLI help.

## `gtk build`

Builds `{name}-{version}.dependencies.zip` and `{name}-{version}.gluewheels.zip` directly under `JOB-DIR`. See [Build & Deploy](build-and-deploy.md) for wheel checks and zip layouts.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--mode host\|container` | `host` | Run `pip` on your host, or inside the worker-arch (`linux/amd64`) Glue image (requires Docker) |

Prints `Wrote zip files to <project_dir>.` on success and omits any wheel whose canonicalized name and exact version match the target Glue release.

## `gtk run`

Runs your entry script with `spark-submit` inside the matching AWS Glue Docker image. See [Test & Run](test-and-run.md) for the local workflow.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--platform native\|worker` | `native` | Use host CPU arch, or force Docker `--platform linux/amd64` |
| `job args...` | *(none)* | Extra tokens (including `-` / `--` flags) passed to your script for `getResolvedOptions` |

`gtk` adds `--JOB_NAME <project.name>` unless you pass `--JOB_NAME` or `--JOB_NAME=...` yourself, and streams container output unchanged.

## `gtk test`

Runs `python3 -m pytest` inside the matching AWS Glue Docker image. See [Test & Run](test-and-run.md) for `PYTHONPATH` and test targeting.

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `JOB-DIR` | `.` | Job folder containing `pyproject.toml` |
| `--platform native\|worker` | `native` | Use host CPU arch, or force Docker `--platform linux/amd64` |
| `pytest args...` | *(configured `tests` dir)* | Extra tokens (including `-` / `--` flags) forwarded to `pytest` |

If `pytest args` is empty or starts with `-`, `gtk` prepends your configured `tests` directory. If it starts with a path, that path replaces `tests`. Container output streams unchanged.

!!! tip "Where to put flags"
    `--mode` (on `build`) and `--platform` (on `run` and `test`) work before or after `JOB-DIR`. All other extra tokens on `run` and `test` — even flags starting with `-` — are forwarded directly to your script or `pytest`.

## Exit codes

Failure codes follow the BSD `sysexits.h` convention (`64`–`78`):

| Code | Meaning | Commands | Typical cause |
| --- | --- | --- | --- |
| `0` | Success | All | Command finished cleanly |
| `1` | Unhandled / child | All | Unexpected error, or your job / `pytest` exited `1` |
| `65` | Dependency / pip error | `build`, `run`, `test` | `pip` failed, unreadable `pip.conf`, non-portable wheel tag, or container dependency install failed |
| `66` | Missing input | `build`, `run`, `test` | `pyproject.toml` is missing or unreadable |
| `69` | Docker unavailable | `build --mode container`, `run`, `test` | `docker` not in `PATH`, launch failure, or Docker exit `125`–`127` |
| `70` | Host packaging error | `build` | Zip write or host packaging error |
| `78` | Config / spec error | `build`, `run`, `test` | Bad TOML, missing field, wrong field type, unsupported `glue_version`, missing `source`/`script`/`tests`, editable install, invalid PEP 508 spec, missing `file:` path, or invalid `#subdirectory=` |

### How container exits pass through (`run` and `test`)

- **Signals (`>= 128`)** pass through directly (for example, `130` for Ctrl-C).
- **Docker CLI failures (`125`–`127`)** map to `69`. On worker-arch runs, `gtk` appends a hint about enabling QEMU or using an `amd64` machine.
- **Dependency install failures** map to `65`, so you can tell them apart from failing tests (`1`).
- **Job or `pytest` exits** pass through unchanged once setup succeeds (for example, `pytest` `1` = test failure, `5` = no tests collected).
