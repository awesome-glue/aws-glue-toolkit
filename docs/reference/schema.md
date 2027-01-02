# `pyproject.toml` Schema

This page lists every field `gtk` reads from `pyproject.toml`. For an annotated example and dependency details, see [Configure](../lifecycle/configure.md).

## `[project]`

| Field | Type | Default | What it controls |
| --- | --- | --- | --- |
| `name` | `string` | *(required)* | Job name used in zip filenames and default `--JOB_NAME` |
| `version` | `string` | `"0.0.0"` | Version string used in zip filenames |
| `dependencies` | `list[string]` | `[]` | Direct PEP 508 dependencies (PyPI, `file:`, or Git) |

## `[tool.aws-glue-toolkit]`

| Field | Type | Default | What it controls |
| --- | --- | --- | --- |
| `glue-version` | `string` | *(required)* | Target AWS Glue 5.0+ release, quoted (e.g. `"6.0"`; see [Glue Runtimes](runtimes.md)). Legacy `glue_version` is accepted with a stderr deprecation warning until `v0.8.0`. |
| `source` | `string` | *(required)* | Source directory, relative to the job root |
| `script` | `string` | *(required)* | Entry script path, relative to `source` |
| `tests` | `string` | `"tests"` | Test directory, relative to the job root |
| `worker-arch` | `"x86_64" \| "arm64"` | Release default (`"x86_64"` for `5.0`/`5.1`/`6.0`) | Target Glue worker CPU architecture (`"arm64"` supported on Glue `6.0`) |
| `dependencies` | `list[string]` | `[]` | Extra PEP 508 strings appended after `project.dependencies` |

## Ignored tables and keys

Any other table — such as `[build-system]`, `[project.optional-dependencies]`, `[tool.ruff]`, `[tool.mypy]`, or `[tool.pytest]` — and any unknown key inside `[project]` or `[tool.aws-glue-toolkit]` is ignored without error (`extra="ignore"`). Watch for typos in optional keys (for example `dependency` instead of `dependencies`, or `worker_arch` instead of `worker-arch`, which is **not** accepted).

## Deprecated keys

- **`glue_version`** (shipped in `v0.6.0`) is still accepted in `v0.7.0`, emits a deprecation warning to `stderr`, and is planned for removal in `v0.8.0`. Rename it to `glue-version`.
- If both `glue-version` and `glue_version` are set to different values (or types), `gtk` exits with code `78`. If they match, `gtk` warns on `stderr` and uses `glue-version`.
- **`worker_arch`** was not in `v0.6.0` and has no alias; it is silently ignored under `extra="ignore"`. Always use `worker-arch`.

## Validation checks

Before running a command, `gtk` confirms that:

- `pyproject.toml` exists and is readable *(exit `66`)*.
- TOML parses cleanly and required fields match the types above; schema errors print one plain line per field *(exit `78`)*.
- `glue-version` and deprecated `glue_version` do not conflict *(exit `78`)*.
- `source` exists as a directory and `script` exists as a file under it *(exit `78`)*.
- `glue-version` matches a bundled Glue release *(exit `78`)*.
- `worker-arch` (when set or passed via `--worker-arch`) is supported by `glue-version` *(exit `78`)*.
- `tests` exists as a directory *(checked on `gtk test` only, even when passing an explicit path argument; exit `78`)*.
- `script` (on `gtk run`) and `source` / `tests` (on `gtk test`) resolve inside `project_dir` *(exit `78`)*.
- Dependency entries are valid PEP 508 specs with no editable installs. Local `file:` paths must exist with valid `#subdirectory=` values. Directories staged for Docker cannot contain broken or cyclic symlinks *(exit `78`)*.

See [CLI & Exit Codes](cli.md#exit-codes) for all exit codes.

## Output filenames

`gtk build` names both archives from `project.name` and `project.version`:

- `{name}-{version}.dependencies.zip`
- `{name}-{version}.gluewheels.zip`

See [Build & Deploy](../lifecycle/build-and-deploy.md#output-archives) for what goes inside each file.
