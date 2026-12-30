# Configure

Set up a job's `pyproject.toml` and dependencies — including local shared libraries, Glue pin overrides, and private package indexes. For the minimal starting folder, see [Quickstart](quickstart.md).

## `pyproject.toml`

`gtk` reads only `[project]` and `[tool.aws-glue-toolkit]` — other tables such as `[tool.ruff]`, `[tool.mypy]`, `[tool.pytest]`, and `[build-system]` are ignored. Click any numbered marker to see what each setting does:

```toml
[project]
name = "orders-etl" # (1)!
version = "0.2.0"
dependencies = [
  "pandas>=2", # (2)!
]

[tool.aws-glue-toolkit]
glue-version = "6.0" # (3)!
worker-arch = "arm64" # (4)!
source = "src" # (5)!
script = "__main__.py" # (6)!
tests = "tests"
dependencies = [
  "shared-utils @ file:../libs/shared-utils", # (7)!
]
```

1. Prefix for both output zips (`orders-etl-0.2.0.*.zip`) and default `--JOB_NAME` during `gtk run`.
2. Direct dependencies override Glue's constraints; matching wheels are omitted from `gluewheels.zip` during `gtk build`.
3. Target AWS Glue 5.0+ runtime (see [Glue Runtimes](runtimes.md)).
4. Optional target Glue worker CPU architecture (`"x86_64"` or `"arm64"`); defaults to `"x86_64"` on Glue `5.0`, `5.1`, and `6.0`. Glue `6.0` supports both (`arm64` corresponds to `.GRAVITON` workers); Glue `5.0` and `5.1` support `"x86_64"` only.
5. `gtk build` packs every `.py` file under `source` except `script` into `.dependencies.zip`, and `gtk test` puts `source` on `PYTHONPATH`.
6. Entry script path relative to `source` (nested paths like `"jobs/orders.py"` work too).
7. Relative `file:` paths resolve from the job root and are copied into Docker without modifying host folders.

See [`pyproject.toml` Schema](schema.md) for defaults, ignored tables, and validation rules.

## Layout & hygiene

- **Prefer a `src/` layout over `source = "."`:** `gtk build` packs every `*.py` file under `source` (except `script`) into `dependencies.zip`. Using `source = "."` sweeps `tests/`, `conftest.py`, local `.venv/` directories, and scratch scripts into the archive deployed to every Glue worker.
- **Keep folders clean:** `source`, `tests`, and local `file:` dependency folders are copied without default exclusions, so removing stale `.venv/`, caches, and scratch files keeps builds fast and `deps.tar` copies small.
- **Be explicit:** set `glue-version`, `worker-arch`, and pinned direct dependencies in `pyproject.toml`, and use a matching host Python `major.minor` when running `gtk build --mode host`.

## Dependencies

For every command, `gtk` combines `project.dependencies` and `tool.aws-glue-toolkit.dependencies` (in that order), validates each entry as a PEP 508 requirement, and applies the selected Glue release's preinstalled pins.

### Supported formats

Blank lines are ignored; all other entries must follow PEP 508:

- **PyPI packages:** `"pandas>=2"`, `"pydantic>=2,<3"`, `"httpx[http2]"`
- **Git repositories:** `"my-pkg @ git+https://github.com/org/repo.git@v1.0.0"` (append `#subdirectory=packages/my-pkg` for a Git monorepo)
- **Local wheel or sdist files:** `"my-lib @ file:../dist/my_lib-0.1.0-py3-none-any.whl"`
- **Local directories:** `"shared-utils @ file:../libs/shared-utils"`

!!! warning "Editable installs are not supported"
    Lines starting with `-e ` or `--editable` fail with exit code `78` because editable installs cannot be bundled for AWS Glue.

### Local libraries (`file:`)

Put relative `file:` paths under `[tool.aws-glue-toolkit].dependencies` so PEP 621 validators do not reject them.

- Relative `file:...` paths resolve from the job root (not your shell's current folder); absolute `file://...` URLs resolve directly.
- Use the full directory path for local subfolders (for example `file:../monorepo/packages/shared-utils`). Existing `file:` directory URLs with `pip`'s `#subdirectory=<relpath>` fragment are also supported; other fragment parameters stay intact.
- Missing paths and invalid `#subdirectory=` values stop with exit code `78` (see [Troubleshooting](troubleshooting/exit-78.md#invalid-file-or-subdirectory-path)).
- **Host vs. Docker:** `gtk build --mode host` rewrites `file:` paths to absolute `file://` URIs. Docker commands (`build --mode container`, `run`, and `test`) copy local files and directories as-is into an ephemeral workspace without modifying host folders, with no default exclusions (keep local package folders clean of `.venv` or caches). Symlinks are dereferenced so links pointing outside the package folder are copied with their targets; broken or cyclic symlinks fail with exit code `78`, hard links are preserved, and special non-regular entries (FIFOs, sockets, device nodes) are skipped (see [Container paths in logs](test-and-run.md#container-paths-in-logs)).

### Version constraints

List every dependency your job uses directly so future Glue upgrades do not remove or break your imports. During `test`, `run`, and `build`, `gtk` passes the selected Glue release's preinstalled pins to `pip` via `constraints.txt` — *except* packages you name directly, so your explicit pins win while unmentioned transitive packages stay aligned with Glue. See [Build & Deploy](build-and-deploy.md#output-archives) for which wheels are omitted from `gluewheels.zip`.

### Private PyPI

For Docker commands (`build --mode container`, `run`, and `test`), `gtk` reads your host pip configuration in standard override order and passes a filtered copy into the container — no extra flags needed.

```ini
[global]
index-url = https://pypi.org/simple
extra-index-url = https://aws:TOKEN@my-domain-123456789012.d.codeartifact.us-east-1.amazonaws.com/pypi/internal/simple/
timeout = 60
cache-dir = /Users/dev/Library/Caches/pip
cert = /etc/ssl/corporate-ca.pem
```

All pip settings — such as `index-url`, `extra-index-url`, `trusted-host`, `timeout`, `cert`, and `client-cert` — transfer into the container except the 8 host-local keys listed below, and environment-variable settings (`:env:.`) are placed under `[global]`. The staged copy lives in an ephemeral temp directory (under a private `0o700` parent) and is removed when the command exits.

When `cert` (a CA bundle file or directory) or `client-cert` (a PEM file) is configured, `gtk` copies it into the staged workspace under `/tmp/gtk-pip-work/certs/...` and rewrites the path in the container `pip.conf`. Missing, unreadable, or invalid cert paths (for example, a directory passed as `client-cert`) fail with exit code `65`.

These **8 host-local keys** are stripped so container `pip` does not fail on missing or conflicting host paths: `cache-dir`, `config-file`, `log`, `prefix`, `python`, `root`, `src`, and `target`.
