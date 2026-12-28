# Exit `65` — Dependencies & `pip`

Dependency resolution, `pip.conf` parsing, wheel portability checks, or container package installs failed. For all exit codes, see [CLI & Exit Codes](../cli.md#exit-codes).

## Incompatible wheel platform tag

```text
wheel foo-1.2.3-cp313-cp313-macosx_14_0_arm64.whl has platform tag(s) macosx_14_0_arm64; expected 'any' or manylinux '*_x86_64' (glibc <= 2.34) for worker_arch='x86_64' in --mode host
```

**Why:** During `gtk build --mode host`, `pip` built a wheel locally for your host OS/CPU (either via sdist fallback or a direct `file:`/`git+` dependency), or fetched a wheel with a `glibc` version above the target Glue release's ceiling.

**Fix:** Run `gtk build . --mode container` (add `--worker-arch x86_64` or `--worker-arch arm64` if overriding `pyproject.toml`) to compile the wheel inside the target AWS Glue image.

## Container dependency install failure

```text
dependency installation failed in container
```

- Exit code **`65`**: dependency installation inside Docker failed before your script or `pytest` started.
- Exit code **`1`**: setup succeeded, and your job or `pytest` exited `1` (for example, failing tests).

## Host `pip.conf` load failure

**Why:** `gtk` could not read or parse your host pip configuration before starting Docker.

**Fix:** Run `pip config debug` on your host to see which files and `PIP_CONFIG_FILE` values pip is reading, then fix any syntax error. (Note: host-local keys like `cache-dir` are stripped automatically, and `cert` / `client-cert` paths are copied into the container — see [Private PyPI](../configure.md#private-pypi). Missing or unreadable `cert` / `client-cert` paths also fail with exit code `65`.)

Still stuck? Search or open an issue on [GitHub Issues](https://github.com/awesome-glue/aws-glue-toolkit/issues).
