# Exit `65` — Dependencies & `pip`

Dependency resolution, `pip.conf` parsing, wheel portability checks, or container package installs failed. For all exit codes, see [CLI & Exit Codes](../reference/cli.md#exit-codes).

## Incompatible wheel platform tag

```text
wheel foo-1.2.3-cp313-cp313-macosx_14_0_arm64.whl has platform tag(s) macosx_14_0_arm64; expected 'any' or manylinux '*_x86_64' (glibc <= 2.34) for worker-arch='x86_64' in --mode host
```

**Why:** In `gtk build --mode host`, `pip` built a wheel for your host OS/CPU (from sdist or a `file:`/`git+` dependency). Or it fetched a wheel with a newer `glibc` than the Glue release allows.

**Fix:** Run `gtk build . --mode container` (add `--worker-arch x86_64` or `--worker-arch arm64` if overriding `pyproject.toml`) to compile the wheel inside the target AWS Glue image.

## Incompatible Python/ABI tag or `Requires-Python`

```text
foo==1.2.3 declares Requires-Python: >=3.12, incompatible with Glue Python 3.11; run with Python 3.11 (e.g. uvx --python 3.11 aws-glue-toolkit build ...) or use --mode container
```

```text
wheel foo-1.2.3-cp313-cp313-manylinux_2_17_x86_64.whl has Python/ABI tag(s) cp313-cp313; expected compatible tag for Glue Python 3.11; run with Python 3.11 (e.g. uvx --python 3.11 aws-glue-toolkit build ...) or use --mode container
```

**Why:** Your host Python does not match the target Glue release (for example, `3.13` targeting Glue `5.1` on `3.11`). As a result, `pip` picked an incompatible package or built a wheel with the wrong Python/ABI tag. `Requires-Python` is checked conservatively against `major.minor.0`, matching `pip --python-version`.

**Fix:** Run `gtk build` with a Python matching Glue (for example, `uvx --python 3.11 aws-glue-toolkit build .`). Or run `gtk build . --mode container`.

## Non-wheel artifact or corrupt wheel metadata

```text
unexpected non-wheel artifact in wheels directory: foo-1.2.3.zip
```

```text
wheel foo-1.2.3-py3-none-any.whl must contain exactly one top-level *.dist-info/METADATA (found 0)
```

**Why:** Common causes in the staging `wheels/` directory:

- A non-`.whl` file or subdirectory appeared in `wheels/`.
- A wheel filename was invalid, or its zip archive could not be read.
- The wheel did not contain exactly one top-level `*.dist-info/METADATA`.
- A mixed-tag wheel had no single tag matching both platform and Python/ABI.
- An sdist build produced no wheel (`no wheel built from source for ...`).

**Fix:** Confirm the dependency builds cleanly into a standard wheel (or build with `gtk build . --mode container`).

## Container dependency install failure

```text
dependency installation failed in container
```

- Exit code **`65`**: dependency installation (or `tar` / `pip` setup returning `126` or `127`) inside Docker failed before your script or `pytest` started.
- Exit code **`1`**: setup succeeded, and your job or `pytest` exited `1` (for example, failing tests).

## Host `pip.conf` or certificate load failure

**Why:** `gtk` could not read or parse your host pip configuration. Or a `cert` / `client-cert` path was missing, unreadable, invalid (such as a directory for `client-cert`), or failed to copy.

**Fix:** Run `pip config debug` on your host to see which files and `PIP_CONFIG_FILE` values pip reads. Fix any syntax errors. Host-local keys like `cache-dir` are stripped automatically. `cert` and `client-cert` paths are copied into the container (see [Private PyPI](../lifecycle/configure.md#private-pypi)). Missing or unreadable cert paths also exit with code `65`.

Still stuck? Search or open an issue on [GitHub Issues](https://github.com/awesome-glue/aws-glue-toolkit/issues).
