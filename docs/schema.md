# `pyproject.toml` Schema

This page lists every field `gtk` reads from `pyproject.toml`. For an annotated example and dependency details, see [Configure](configure.md).

## `[project]`

| Field | Type | Default | What it controls |
| --- | --- | --- | --- |
| `name` | `string` | *(required)* | Job name used in zip filenames and default `--JOB_NAME` |
| `version` | `string` | `"0.0.0"` | Version string used in zip filenames |
| `dependencies` | `list[string]` | `[]` | Direct PEP 508 dependencies (PyPI, `file:`, or Git) |

## `[tool.aws-glue-toolkit]`

| Field | Type | Default | What it controls |
| --- | --- | --- | --- |
| `glue_version` | `string` | *(required)* | Target AWS Glue 5.0+ release, quoted (e.g. `"6.0"`; see [Glue Runtimes](runtimes.md)) |
| `source` | `string` | *(required)* | Source directory, relative to the job root |
| `script` | `string` | *(required)* | Entry script path, relative to `source` |
| `tests` | `string` | `"tests"` | Test directory, relative to the job root |
| `worker_arch` | `"x86_64" \| "arm64"` | Release default (`"x86_64"` for `5.0`/`5.1`/`6.0`) | Target Glue worker CPU architecture (`"arm64"` supported on Glue `6.0`) |
| `dependencies` | `list[string]` | `[]` | Extra PEP 508 strings appended after `project.dependencies` |

## Ignored tables and keys

Any other table — such as `[build-system]`, `[project.optional-dependencies]`, `[tool.ruff]`, `[tool.mypy]`, or `[tool.pytest]` — and any unknown key inside `[project]` or `[tool.aws-glue-toolkit]` is ignored without error. Watch for typos in optional keys (for example `dependency` instead of `dependencies`).

## Validation checks

Before running a command, `gtk` confirms that:

- `pyproject.toml` exists and is readable *(exit `66`)*.
- TOML parses cleanly and required fields match the types above *(exit `78`)*.
- `source` exists as a directory and `script` exists as a file under it *(exit `78`)*.
- `glue_version` matches a bundled Glue release *(exit `78`)*.
- `worker_arch` (when set or passed via `--worker-arch`) is supported by `glue_version` *(exit `78`)*.
- `tests` exists as a directory *(checked on `gtk test` only; exit `78`)*.
- Dependency entries are valid PEP 508 specs with no editable installs, existing `file:` paths, and valid `#subdirectory=` values *(exit `78`)*.

See [CLI & Exit Codes](cli.md#exit-codes) for all exit codes.

## Output filenames

`gtk build` names both archives from `project.name` and `project.version`:

- `{name}-{version}.dependencies.zip`
- `{name}-{version}.gluewheels.zip`

See [Build & Deploy](build-and-deploy.md#output-archives) for what goes inside each file.
