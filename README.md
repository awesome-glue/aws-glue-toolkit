<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/awesome-glue/aws-glue-toolkit/main/docs/assets/toolkit-horizontal-dark.svg">
    <img alt="AWS Glue Toolkit" src="https://raw.githubusercontent.com/awesome-glue/aws-glue-toolkit/main/docs/assets/toolkit-horizontal-color.svg" width="420">
  </picture>
</p>

<p align="center">
  <a href="https://pypi.org/project/aws-glue-toolkit/"><img alt="PyPI" src="https://img.shields.io/pypi/v/aws-glue-toolkit"></a>
  <a href="https://github.com/awesome-glue/aws-glue-toolkit/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/awesome-glue/aws-glue-toolkit/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/awesome-glue/aws-glue-toolkit/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/github/license/awesome-glue/aws-glue-toolkit"></a>
</p>

Build validated, pin-pruned `gluewheels.zip` (`--additional-python-modules`) and `dependencies.zip` (`--extra-py-files`) archives for **AWS Glue 5.0, 5.1, and 6.0** (`x86_64` and Graviton `arm64`). Run `pytest` and `spark-submit` locally from one `pyproject.toml`, without bash packaging scripts.

## Why AWS Glue Toolkit?

Plain `pip` misses packaging bugs that break later on AWS Glue:

- macOS wheels built on developer machines
- `manylinux` wheels above Glue's `glibc 2.34` limit
- wrong CPU architecture (`x86_64` vs Graviton `arm64`)
- `Requires-Python` mismatches (`3.11` vs `3.13`)
- redundant wheels already preinstalled in the Glue runtime

`gtk build` validates every wheel before packaging. It constrains transitive packages against the target Glue release, excludes exact preinstalled pins from `gluewheels.zip`, and fails fast with BSD `sysexits` codes.

On an Apple Silicon Mac targeting Glue `6.0` (`x86_64`), the default `--mode host` rejects incompatible wheels before packaging (exit `65`, line breaks added for readability):

```console
$ gtk build .
wheel foo-1.2.3-cp313-cp313-macosx_14_0_arm64.whl has platform tag(s)
macosx_14_0_arm64; expected 'any' or manylinux '*_x86_64' (glibc <= 2.34)
for worker-arch='x86_64' in --mode host
```

Re-run with `--mode container` to build Linux wheels inside the Glue `6.0` image. Exact preinstalled pins (`pandas==2.3.3`, `numpy==2.4.4`, etc.) are excluded from `gluewheels.zip`:

```console
$ gtk build . --mode container
Wrote x86_64 zip files to /path/to/my-glue-job.
```

## Installation

Requires Python `3.11+` (match `3.13` for Glue `6.0` or `3.11` for Glue `5.0`/`5.1` in default `--mode host`).

```bash
pip install aws-glue-toolkit
# or: uv tool install aws-glue-toolkit
# or: pipx install aws-glue-toolkit
```

Install [Docker](https://docs.docker.com/get-docker/) for `run`, `test`, and `build --mode container`. To try `gtk build` without installing, see [Existing Repo](https://awesome-glue.github.io/aws-glue-toolkit/guides/existing-repo/).

## Usage

A Glue job is a directory with a `pyproject.toml` and a source tree (see [Quickstart](https://awesome-glue.github.io/aws-glue-toolkit/lifecycle/quickstart/) for copy-paste starter files):

```text
my-glue-job/
├── pyproject.toml
├── src/
│   └── __main__.py
└── tests/
    └── test_example.py
```

Configure the job in `pyproject.toml`:

```toml
[project]
name = "my-glue-job"
version = "0.1.0"
dependencies = ["pandas==2.3.3", "pydantic>=2"]

[tool.aws-glue-toolkit]
glue-version = "6.0"
source = "src"
script = "__main__.py"
tests = "tests"
```

Then run:

```bash
cd my-glue-job
gtk test .                     # pytest inside the AWS Glue 6.0 image
gtk run .                      # spark-submit inside the AWS Glue 6.0 image
gtk build . --mode container   # writes *.dependencies.zip and *.gluewheels.zip
```

Default `gtk build .` (`--mode host`) needs no Docker for pure-Python packages or matching Linux hosts. Glue `6.0` preinstalls `pandas==2.3.3`, so pinning it excludes it from `gluewheels.zip`.

## Configuration

Each job directory must contain `pyproject.toml`. `gtk` reads only the fields below and ignores all other keys. Create `source` and `script` before you run `gtk`.

| Field | Required | Default | Description |
| --- | --- | --- | --- |
| `project.name` | yes | — | Job name; sets artifact names and default `--JOB_NAME` |
| `project.version` | no | `0.0.0` | Job version; sets artifact names |
| `project.dependencies` | no | `[]` | Direct PEP 508 dependencies (PyPI, `file:`, Git) |
| `tool.aws-glue-toolkit.glue-version` | yes | — | Target Glue release: `5.0`, `5.1`, or `6.0` ([Glue Runtimes](https://awesome-glue.github.io/aws-glue-toolkit/reference/runtimes/); deprecated `glue_version` accepted until `v0.8.0`) |
| `tool.aws-glue-toolkit.source` | yes | — | Source directory, relative to the job root |
| `tool.aws-glue-toolkit.script` | yes | — | Entry script, relative to `source` |
| `tool.aws-glue-toolkit.tests` | no | `tests` | Test directory, relative to the job root |
| `tool.aws-glue-toolkit.worker-arch` | no | release default | Worker CPU architecture: `x86_64` (`5.0`, `5.1`, `6.0`) or `arm64` (`6.0` only) |
| `tool.aws-glue-toolkit.dependencies` | no | `[]` | Extra PEP 508 specs merged after `project.dependencies`; recommended for relative `file:` paths (see [Configure](https://awesome-glue.github.io/aws-glue-toolkit/lifecycle/configure/)) |

## Commands

`JOB-DIR` defaults to `.` on **`build`**, **`run`**, and **`test`**.

| Command | Usage |
| --- | --- |
| `build` | `gtk build [JOB-DIR] [--mode host\|container] [--worker-arch x86_64\|arm64]` |
| `run` | `gtk run [JOB-DIR] [--worker-arch x86_64\|arm64] [args...]` |
| `test` | `gtk test [JOB-DIR] [--worker-arch x86_64\|arm64] [pytest args...]` |

Run `gtk COMMAND --help` for all flags.

For `build --mode container`, `run`, and `test`, `gtk` copies your host [pip configuration](https://pip.pypa.io/en/stable/topics/configuration/) (stripping host-local keys) and `cert`/`client-cert` files into the container. See [Private PyPI](https://awesome-glue.github.io/aws-glue-toolkit/guides/private-pypi/) for setup details.

## Build artifacts

| File | Glue parameter | Contents |
| --- | --- | --- |
| `{name}-{version}.dependencies.zip` | `--extra-py-files` | All `.py` files under `source`, except the entry script |
| `{name}-{version}.gluewheels.zip` | `--additional-python-modules` (Glue 5.0+) | `wheels/requirements.txt` and `*.whl` files not matching Glue pins ([AWS Glue docs](https://docs.aws.amazon.com/glue/latest/dg/aws-glue-programming-python-libraries.html)); same filename for all architectures |

## Exit codes

Failure codes follow the BSD `sysexits` convention (64–78):

| Code | Meaning |
| --- | --- |
| 65 | `pip`, host `pip.conf`, wheel compatibility, or dependency install failure (`build`, `run`, `test`) |
| 66 | `pyproject.toml` missing or unreadable |
| 69 | Docker unavailable, launch failure, or exit `125`–`127` before container setup (`build --mode container`, `run`, `test`) |
| 70 | Host zip or packaging failure (`build` only) |
| 78 | Invalid `pyproject.toml`, job layout, `glue-version`, `worker-arch`, or dependency spec |

Exit code `0` means success. Exit code `1` covers unhandled errors, CLI parse errors, and failing tests. In `run` and `test`, container exit codes and signals (`>= 128`) pass through after setup succeeds. See [CLI & Exit Codes](https://awesome-glue.github.io/aws-glue-toolkit/reference/cli/#exit-codes) for full details.

## License

Licensed under the MIT License. See [LICENSE](https://github.com/awesome-glue/aws-glue-toolkit/blob/main/LICENSE).

---

*Independent, community-maintained project. Not affiliated with, endorsed by, or sponsored by Amazon Web Services (AWS). AWS, AWS Glue, and related marks are trademarks of Amazon.com, Inc. or its affiliates.*
