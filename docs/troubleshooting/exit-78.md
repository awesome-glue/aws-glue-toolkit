# Exit `78` — Config & specs

`pyproject.toml` validation, job layout checks, `glue-version`, or dependency specs failed. For all exit codes, see [CLI & Exit Codes](../cli.md#exit-codes).

## Conflicting `glue-version` and deprecated `glue_version`

```text
conflicting 'glue-version' and deprecated 'glue_version' in [tool.aws-glue-toolkit]; keep only 'glue-version'
```

**Why:** Both `glue-version` and deprecated `glue_version` (scheduled for removal in `v0.8.0`) are set to different values or types.

**Fix:** Remove `glue_version` and keep only `glue-version`.

## Missing fields or wrong field types

```text
tool.aws-glue-toolkit.glue-version: missing required field
tool.aws-glue-toolkit.glue-version: must be a string
tool.aws-glue-toolkit.worker-arch: Input should be 'x86_64' or 'arm64'
```

**Why:** A required field is missing or has the wrong TOML type (for example, unquoted `glue-version = 6.0`, a string instead of a list, or a non-table value for `[tool]` / `[tool.aws-glue-toolkit]`).

**Fix:** Quote string values and match the types in [`pyproject.toml` Schema](../schema.md).

## Unsupported Glue version

```text
unsupported glue version: '4.0'
```

**Why:** There is no bundled Glue release for that version string.

**Fix:** Use a bundled AWS Glue 5.0+ release listed in [Glue Runtimes](../runtimes.md).

## Unsupported `worker-arch`

```text
unsupported worker-arch 'arm64' for Glue 5.1 (supported: x86_64)
```

**Why:** `tool.aws-glue-toolkit.worker-arch` or `--worker-arch` is valid (`"x86_64"` or `"arm64"`) but not supported by the selected `glue-version`.

**Fix:** Use `"x86_64"` on Glue `5.0` and `5.1`, or switch `glue-version` to `"6.0"` for `"arm64"` (Graviton) workers. (Invalid strings passed to `--worker-arch` on the CLI, such as `amd64`, are rejected by `cyclopts` with exit code `1`.)

## Editable install rejected

```text
editable installs are not supported for Glue deployment
```

**Why:** A dependency entry starts with `-e ` or `--editable`.

**Fix:** Replace it with a regular `file:` requirement:

```toml
[tool.aws-glue-toolkit]
dependencies = [
  "shared-utils @ file:../libs/shared-utils",
]
```

## Invalid `file:` or `#subdirectory=` path

| Error message | Fix |
| --- | --- |
| `dependency path does not exist: ...` | Check the path relative to the job root (not your shell directory) |
| `multiple subdirectory fragments are not supported` | Keep only one `subdirectory=` key in the `#...` fragment |
| `subdirectory fragment must not be empty` | Add a value after `subdirectory=` or remove the fragment |
| `subdirectory must be relative: ...` | Remove the leading `/` |
| `subdirectory escapes base path: ...` | Point to a path inside the `file:` URL's base directory |

## Missing `tests` directory

```text
tests directory not found: /path/to/job/tests
```

**Fix:** Create the folder or update `tool.aws-glue-toolkit.tests` to match your layout.

Still stuck? Search or open an issue on [GitHub Issues](https://github.com/awesome-glue/aws-glue-toolkit/issues).
