# Build & Deploy

Once your tests pass locally, `gtk build` turns your job into the exact two zip archives AWS Glue expects. For syntax, flags, and exit codes, see [CLI & Exit Codes](cli.md#gtk-build).

## Host vs container builds

Pick where `pip` resolves and builds wheels:

=== "--mode host (default)"

    Runs your local `python -m pip` with **no Docker required**:

    1. Rewrites any `file:` paths to absolute host `file://` URIs.
    2. Builds wheels for direct path or Git dependencies (skipping re-download in step 4 by PEP 503 package name, not version).
    3. Resolves transitive dependencies with Glue constraints.
    4. Downloads binary wheels matching the target `worker-arch` (`x86_64` or `aarch64`), all compatible `manylinux` tags up to the release's `glibc` (`2.34` — contiguous `manylinux_2_34_*` down to `manylinux_2_17_*`, plus `manylinux2014_*`, and `manylinux2010_x86_64`/`manylinux1_x86_64` on `x86_64`), and the target Python version.
    5. Falls back to downloading the sdist and building a wheel locally when `pip download` reports `"no matching distribution found"` (which also covers `Requires-Python` mismatches and exhausted retries; failures still exit with code `65`).

    **Use when:** your dependencies are pure Python or already publish compatible `manylinux` wheels for the target architecture, and you want fast local or CI builds.

    !!! note "Host Python version and environment markers"
        `--mode host` expects your host Python `major.minor` version to match the target Glue release (for example, `3.11` for Glue `5.0`/`5.1`, `3.13` for Glue `6.0`). When it differs, `gtk` prints a warning to `stderr` and continues so compatible pure-Python or `abi3` builds still succeed, while rejecting wheels that Glue cannot install. Dependency resolution (`pip install --dry-run --report`) also evaluates PEP 508 environment markers (`sys_platform`, `platform_machine`, `python_version`) on the host. Use `--mode container` when a dependency graph depends on target OS, CPU architecture, or Python version, or when an sdist compiles optional C extensions.

=== "--mode container"

    Runs `python3 -m pip wheel` inside the official AWS Glue Docker image matching `--worker-arch` (or `pyproject.toml`'s `worker-arch`):

    1. Snapshots your host `pip.conf` and stages local `file:` dependencies.
    2. Launches the target Glue image with `--platform linux/amd64` (`x86_64`) or `--platform linux/arm64` (`arm64`) and a writable staging directory (see [Container paths in logs](test-and-run.md#container-paths-in-logs)).
    3. Compiles wheels with the container's own Python, glibc, and toolchain.

    **Use when:** a dependency has C/Rust extensions without a compatible prebuilt `manylinux` wheel, or you need Glue image OS/ABI parity. Cross-architecture builds (for example `arm64` on an `x86_64` host, or `x86_64` on Apple Silicon) require QEMU emulation (or Rosetta on Apple Silicon for `linux/amd64`) or a matching host. On Apple Silicon targeting Glue `6.0` `arm64`, the container runs natively without QEMU (host `pip wheel` still produces `macosx_*_arm64` wheels, not Linux `aarch64`).

## Target architecture (`--worker-arch`)

`gtk build` resolves the target architecture from `--worker-arch x86_64|arm64`, falling back to `tool.aws-glue-toolkit.worker-arch` in `pyproject.toml` (and then the Glue release default: `"x86_64"` for `5.0`, `5.1`, and `6.0`). Passing `arm64` for Glue `5.0` or `5.1` exits with code `78`.

!!! warning "Overwriting `.gluewheels.zip` when building both architectures"
    Output filenames stay `{name}-{version}.gluewheels.zip` without an architecture suffix. If you build both `x86_64` and `arm64` in the same directory, move or rename the first archive before running the second build.

## Wheel portability checks

Before omitting Glue-pinned packages or creating `gluewheels.zip`, `gtk` checks that `wheels/` contains only valid `*.whl` files and validates every wheel's tags and `Requires-Python` metadata against the target `worker-arch`, `glibc` cap (`<= 2.34` on Glue `5.0`, `5.1`, and `6.0`), and Glue Python version (checked as `major.minor.0`):

- **Wheel-only directory:** non-`.whl` files or subdirectories fail with exit code `65`.
- **Joint tag check:** at least one `(interpreter, abi, platform)` tag must match both the target Glue Python/ABI (`cp<XY>`, `abi3`, `py3`, etc.) and an allowed platform tag below:

| Build mode | Allowed wheel platform tags |
| --- | --- |
| `--mode host` | `any`, or compatible `manylinux` tags for the target wheel arch (`x86_64` or `aarch64`) with `glibc <= 2.34` (including `manylinux2014_*`, and `manylinux2010_x86_64`/`manylinux1_x86_64` on `x86_64`) |
| `--mode container` | `any`, `linux_<wheel_arch>`, or compatible `manylinux` tags for the target wheel arch with `glibc <= 2.34` |

- **`Requires-Python`:** checked against `major.minor.0` during resolution (`report.json`) and again from each wheel's top-level `*.dist-info/METADATA`. Missing, empty, or unparsable `Requires-Python` values are ignored (matching `pip`); corrupt wheel archives or missing/ambiguous `METADATA` fail with exit code `65`.

If a wheel fails any check (for example, a macOS wheel, a host-built `linux_<arch>` wheel in `--mode host`, a wrong-architecture wheel, a wheel built against a newer `glibc`, a `cp313` wheel for Glue `5.1`, or `Requires-Python: >=3.12`), `gtk build` stops with exit code `65` and names the wheel. In `--mode host`, run with a matching Python (for example, `uvx --python 3.11 aws-glue-toolkit build ...`) or re-run with `gtk build . --mode container` (and `--worker-arch` if overriding `pyproject.toml`).

## Output archives

Both files are written directly next to `pyproject.toml`:

### `{name}-{version}.dependencies.zip`

- **Attach to:** `--extra-py-files`
- **Contains:** every `*.py` file under `source` (keeping relative paths), **except** the entry script.

!!! warning "Avoid `source = \".\"`"
    Setting `source = "."` sweeps `tests/`, `conftest.py`, and any local `.venv/` into `dependencies.zip`. See [Layout & hygiene](configure.md#layout-hygiene).

### `{name}-{version}.gluewheels.zip`

- **Attach to:** `--additional-python-modules`
- **Contains:**

    - :lucide-file-archive: `{name}-{version}.gluewheels.zip`
        - :lucide-folder: `wheels/`
            - :lucide-file-text: `requirements.txt` — sorted `name==version` list of kept wheels (empty when every wheel is omitted)
            - :lucide-package: `*.whl` — wheels not matching Glue's preinstalled pins

After checking portability, `gtk` drops any wheel whose canonicalized name (PEP 503) and exact version match the target Glue release (see [Glue Runtimes](runtimes.md)).

!!! example "Overriding a Glue pin"
    Glue 6.0 pins `pandas==2.3.3` and `numpy==2.4.4`. Because every directly declared package is dropped from `constraints.txt` regardless of its version specifier:

    - Declare `"pandas>=2"` → `pip` resolves the latest `pandas>=2` on your index (not necessarily `2.3.3`); `pandas` is omitted from `gluewheels.zip` only if it resolves to `2.3.3`.
    - Declare `"pandas==2.3.3"` → `pandas` is **omitted** from `gluewheels.zip`.
    - Declare `"pandas==2.2.3"` → `2.2.3` is **kept** in `gluewheels.zip`, and unmentioned transitive `numpy` stays constrained at `2.4.4`.

## Deploying to AWS Glue

Upload the entry script and both zip archives to Amazon S3, then point your Glue job at them:

| Glue job setting | Value |
| --- | --- |
| Script location | `s3://<bucket>/<prefix>/{script}` |
| `--extra-py-files` | `s3://<bucket>/<prefix>/{name}-{version}.dependencies.zip` |
| `--additional-python-modules` | `s3://<bucket>/<prefix>/{name}-{version}.gluewheels.zip` |

See AWS's documentation on [using Python libraries with AWS Glue](https://docs.aws.amazon.com/glue/latest/dg/aws-glue-programming-python-libraries.html) for S3 URI formatting details.
