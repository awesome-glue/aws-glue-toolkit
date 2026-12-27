# Build & Deploy

Once your tests pass locally, `gtk build` turns your job into the exact two zip archives AWS Glue expects. For syntax, flags, and exit codes, see [CLI & Exit Codes](cli.md#gtk-build).

## Host vs container builds

Pick where `pip` resolves and builds wheels:

=== "--mode host (default)"

    Runs your local `python -m pip` with **no Docker required**:

    1. Rewrites any `file:` paths to absolute host `file://` URIs.
    2. Builds wheels for direct path or Git dependencies.
    3. Resolves transitive dependencies with Glue constraints.
    4. Downloads binary wheels matching Glue's wheel platform (for example `manylinux2014_x86_64`) and Python version.
    5. Falls back to downloading the sdist and building a wheel locally if no matching binary wheel exists.

    **Use when:** your dependencies are pure Python or already publish `manylinux2014_x86_64` wheels, and you want fast local or CI builds.

=== "--mode container"

    Runs `python3 -m pip wheel` inside the official AWS Glue `linux/amd64` Docker image:

    1. Snapshots your host `pip.conf` and stages local `file:` dependencies.
    2. Launches the target Glue image with `--platform linux/amd64` and a writable staging directory (see [Container paths in logs](test-and-run.md#container-paths-in-logs)).
    3. Compiles wheels with the container's own Python, glibc, and toolchain.

    **Use when:** a dependency has C/Rust extensions without a prebuilt `manylinux2014_x86_64` wheel on PyPI, or you need exact Glue ABI parity. On ARM machines (such as Apple Silicon), this requires QEMU emulation or an `amd64` host.

## Wheel portability checks

Before omitting Glue-pinned packages or creating `gluewheels.zip`, `gtk` checks every wheel's platform tag so you do not accidentally upload a macOS or ARM binary to AWS Glue:

| Build mode | Allowed wheel platform tags |
| --- | --- |
| `--mode host` | `any`, or Glue's exact wheel platform (e.g. `manylinux2014_x86_64`) |
| `--mode container` | `any`, Glue's wheel platform, `linux_<arch>`, or any `manylinux*_<arch>` for the worker architecture |

If a wheel fails this check (for instance, a macOS or ARM wheel built on the host), `gtk build` stops with exit code `65` and names the wheel. Re-run with `gtk build . --mode container` to compile it for Glue workers.

## Output archives

Both files are written directly next to `pyproject.toml`:

### `{name}-{version}.dependencies.zip`

- **Attach to:** `--extra-py-files`
- **Contains:** every `*.py` file under `source` (keeping relative paths), **except** the entry script.

### `{name}-{version}.gluewheels.zip`

- **Attach to:** `--additional-python-modules`
- **Contains:**

    - :lucide-file-archive: `{name}-{version}.gluewheels.zip`
        - :lucide-folder: `wheels/`
            - :lucide-file-text: `requirements.txt` — sorted `name==version` list of kept wheels
            - :lucide-package: `*.whl` — wheels not matching Glue's preinstalled pins

After checking portability, `gtk` drops any wheel whose canonicalized name (PEP 503) and exact version match the target Glue release (see [Glue Runtimes](runtimes.md)).

!!! example "Overriding a Glue pin"
    Glue 6.0 pins `pandas==2.3.3` and `numpy==2.4.4`.

    - Declare `"pandas>=2"` → `pip` picks `2.3.3`, and `pandas` is **omitted** from `gluewheels.zip`.
    - Declare `"pandas==2.2.3"` → `pandas` is dropped from `constraints.txt`, `2.2.3` is **kept** in `gluewheels.zip`, and `numpy` stays pinned at `2.4.4`.

## Deploying to AWS Glue

Upload the entry script and both zip archives to Amazon S3, then point your Glue job at them:

| Glue job setting | Value |
| --- | --- |
| Script location | `s3://<bucket>/<prefix>/{script}` |
| `--extra-py-files` | `s3://<bucket>/<prefix>/{name}-{version}.dependencies.zip` |
| `--additional-python-modules` | `s3://<bucket>/<prefix>/{name}-{version}.gluewheels.zip` |

See AWS's documentation on [using Python libraries with AWS Glue](https://docs.aws.amazon.com/glue/latest/dg/aws-glue-programming-python-libraries.html) for S3 URI formatting details.
