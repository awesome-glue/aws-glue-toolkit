# AWS Glue Toolkit

A streamlined command-line utility designed to simplify the AWS Glue development lifecycle.

> **Disclaimer:** This is an independent, community-maintained project. It is **not** affiliated with, endorsed by, or sponsored by Amazon Web Services (AWS). AWS, AWS Glue, and related marks are trademarks of Amazon.com, Inc. or its affiliates.

## Installation

Requires Python 3.11+. Install [Docker](https://docs.docker.com/get-docker/) for `run`, `test`, and `gtk build --mode container`; the Glue image is pulled on first use. Default `gtk build` uses host pip (`--mode host`).

```bash
pip install aws-glue-toolkit
```

## Example

A Glue job is a directory with a `pyproject.toml` and a source tree. Given this layout:

```
my-glue-job/
  pyproject.toml
  src/
    __main__.py
  tests/
    test_example.py
```

Configure the job in `pyproject.toml`:

```toml
[project]
name = "my-glue-job"
version = "0.1.0"
dependencies = ["pandas>=2"]

[tool.aws-glue-toolkit]
glue-version = "6.0"
source = "src"
script = "__main__.py"
tests = "tests"
```

Then run:

```bash
cd my-glue-job
gtk build .
gtk run .
gtk test .
```

## Configuration

Each job is a directory containing `pyproject.toml`. `gtk` reads the `[project]` and `[tool.aws-glue-toolkit]` fields in the table below. Other keys in the file are skipped. The `source` directory and entry `script` must exist before `gtk` runs.

| Field | Required | Default | Description |
| --- | --- | --- | --- |
| `project.name` | yes | — | Job name; used in artifact file names |
| `project.version` | no | `0.0.0` | Job version; used in artifact file names |
| `project.dependencies` | no | `[]` | Direct dependencies (PEP 508: PyPI, `file:`, Git) |
| `tool.aws-glue-toolkit.glue-version` | yes | — | Glue release; bundled pins for `5.0`, `5.1`, and `6.0` (deprecated `glue_version` accepted until `v0.8.0`) |
| `tool.aws-glue-toolkit.source` | yes | — | Source directory, relative to the job root |
| `tool.aws-glue-toolkit.script` | yes | — | Entry script, relative to `source` |
| `tool.aws-glue-toolkit.tests` | no | `tests` | Test directory, relative to the job root |
| `tool.aws-glue-toolkit.worker-arch` | no | release default | Target Glue worker CPU architecture (`"x86_64"` or `"arm64"`; `"x86_64"` for `5.0`/`5.1`/`6.0`, `"arm64"` supported on `6.0`) |
| `tool.aws-glue-toolkit.dependencies` | no | `[]` | Extra PEP 508 strings merged after `project.dependencies`; recommended for relative `file:` paths (supports `#subdirectory=`; local directories are staged into the container without modifying host source trees) |

## Commands

`[JOB-DIR]` is the job directory (default `.`) on **`build`**, **`run`**, and **`test`**.

| Command | Usage |
| --- | --- |
| build | `gtk build [JOB-DIR] [--mode host\|container] [--worker-arch x86_64\|arm64]` |
| run | `gtk run [JOB-DIR] [--worker-arch x86_64\|arm64] [args...]` |
| test | `gtk test [JOB-DIR] [--worker-arch x86_64\|arm64] [pytest args...]` |

Run `gtk COMMAND --help` for flags and behavior (for example `gtk build --help`).

For `build --mode container`, `run`, and `test`, `gtk` snapshots the host [pip configuration](https://pip.pypa.io/en/stable/topics/configuration/) for pip inside the container.

## Build artifacts

Use `gtk build` to verify dependencies against Glue runtime pins. It writes two zips under the job directory:

| File | Glue parameter | Contents |
| --- | --- | --- |
| `{name}-{version}.dependencies.zip` | `--extra-py-files` | `.py` files under `source`, except the entry script |
| `{name}-{version}.gluewheels.zip` | `--additional-python-modules` (Glue 5.0+) | `wheels/requirements.txt` and `*.whl` ([AWS Glue docs](https://docs.aws.amazon.com/glue/latest/dg/aws-glue-programming-python-libraries.html)); filename stays unchanged across architectures |

## Exit codes

Documented failure codes follow the Berkeley `sysexits` convention in the 64–78 band:

| Code | Meaning |
| --- | --- |
| 65 | Pip, host `pip.conf`, or dependency resolution/install failure (`build`, `run`, or `test`) |
| 66 | `pyproject.toml` missing or unreadable |
| 69 | Docker not available, failed to launch, or exit `125`–`127` without `status.json` (`build --mode container`, `run`, and `test`) |
| 70 | **`build` only:** zip or other packaging failure on the host |
| 78 | Invalid `pyproject.toml`, job layout (missing `source`, `script`, or `tests`, or paths escaping `project_dir` in `run`/`test`), conflicting `glue-version` / deprecated `glue_version`, unsupported `glue-version` or `worker-arch`, or invalid dependency (including broken/cyclic symlinks) |

Success is `0`; unhandled errors and CLI parse errors (such as an invalid `--worker-arch`) are `1`. **`build`** uses the codes above (signals `>= 128` in `build --mode container` map to `65`). **`run`** and **`test`** return the container command’s exit code when Docker launch and dependency setup succeed (pytest exit code `1` means failing tests); signal terminations (`>= 128`, such as `130` for Ctrl-C) pass through unchanged.

## License

This project is licensed under the MIT License — see the [LICENSE](https://github.com/awesome-glue/aws-glue-toolkit/blob/main/LICENSE) file for details.
