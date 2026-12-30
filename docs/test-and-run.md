# Test & Run

`gtk test` and `gtk run` execute inside the official AWS Glue Docker image matching your `glue-version` (Docker required). For full syntax, flags, and exit codes, see [CLI & Exit Codes](cli.md).

!!! note "No AWS credentials forwarded"
    `gtk` does not mount `~/.aws` or pass `AWS_*` environment variables into Docker. Keep unit tests and smoke runs free of live AWS calls.

## Running tests (`gtk test`)

`gtk test` installs job dependencies into `/tmp/gtk-python` (when declared), puts your configured `source` directory on `PYTHONPATH` (after `/tmp/gtk-python`), and runs `python3 -m pytest -o cache_dir=/tmp/gtk-pytest-cache` inside the Glue container (so no `.pytest_cache` is written on the host).

- **No extra args or flags first (`-v`, `-k ...`):** `gtk` prepends your configured `tests` directory.
- **A path first (`tests/test_orders.py`):** your path replaces `tests` so you can target a single file or test function (the configured `tests` directory must still exist).

```bash
gtk test .
gtk test . -v -k "normalize" --maxfail=1
gtk test . tests/test_orders.py -q
```

## Running the job (`gtk run`)

When you run `gtk run`, `gtk`:

1. Installs dependencies into `/tmp/gtk-python` (when declared) using your host `pip.conf`, staged `file:` dependencies, and Glue constraints.
2. Passes `--JOB_NAME <project.name>` unless you supply `--JOB_NAME` yourself.
3. Runs `spark-submit` on your entry script under `/home/hadoop/workspace`, streams output live, shuts down the PySpark driver JVM cleanly to avoid leftover-thread hangs, and exits with your script's status code.

The entry script runs as `__main__` with its parent directory at `sys.path[0]`. If `script` is nested inside `source` (for example `jobs/orders.py`), `source` itself is not added to `PYTHONPATH` during `gtk run`.

Extra arguments after `JOB-DIR` go straight to your script for `getResolvedOptions`:

```bash
gtk run . --INPUT_PATH s3://example-bucket/raw/ --ENV staging
gtk run . --JOB_NAME custom-job-run --DRY_RUN true
```

## `--worker-arch`: host native vs Glue worker architecture

| Invocation | Container arch | Best for |
| --- | --- | --- |
| *(omitted — default)* | Host native architecture (multi-arch image) | Fast everyday iteration without QEMU |
| `--worker-arch x86_64` | `linux/amd64` | Verifying standard `x86_64` Glue workers |
| `--worker-arch arm64` | `linux/arm64` | Verifying Glue `6.0` `.GRAVITON` workers |

- When `--worker-arch` is omitted and your host architecture differs from `tool.aws-glue-toolkit.worker-arch` in `pyproject.toml`, `gtk` prints a one-line `Note:` to `stderr` before launching Docker reminding you to pass `--worker-arch <arch>` for worker parity.
- Cross-architecture runs require QEMU emulation (or Rosetta on Apple Silicon for `linux/amd64`) or a matching host, and fail with exit code `69` if emulation is unavailable (no fallback to native).
- In CI, pass `--worker-arch x86_64` or `--worker-arch arm64` explicitly to match `pyproject.toml` (changing `worker-arch` in `pyproject.toml` on Glue `6.0` does not fail a stale `--worker-arch` CI command).
- On Docker engines using the classic image store (containerd image store disabled), pulling another architecture for the same multi-arch tag (such as `public.ecr.aws/glue/aws-glue-libs:6.0`) overwrites the local tag reference. Omitting `--platform` then reuses that cached wrong-arch image under QEMU (emitting Docker's platform-mismatch warning) instead of re-pulling native; run `docker pull --platform linux/<arch> <image>` to restore your native architecture. With containerd enabled, keeping both architectures roughly doubles image disk usage.

## Container paths in logs

If a log message mentions a `/tmp/gtk-*` path, here is what it points to:

| Container path | Contents |
| --- | --- |
| `/home/hadoop/workspace` | Your mounted job folder (working directory) |
| `/tmp/gtk-pip-work` | Staged `pip.conf`, requirements, constraints, `files/`, and `deps.tar` |
| `/tmp/gtk-src` | Extracted local directory `file:` dependencies |
| `/tmp/gtk-staging` | Wheel build output for `gtk build --mode container` |
| `/tmp/gtk-python` | Installed dependencies during `gtk run` and `gtk test` |
| `/tmp/gtk-pytest-cache` | `pytest` cache directory during `gtk test` (avoids host `.pytest_cache`) |
