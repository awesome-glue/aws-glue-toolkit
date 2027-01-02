# Test & Run

`gtk test` and `gtk run` execute inside the official AWS Glue Docker image matching your `glue-version` (Docker required). For full syntax, flags, and exit codes, see [CLI & Exit Codes](../reference/cli.md).

!!! note "No AWS credentials forwarded"
    `gtk` does not mount `~/.aws` or pass `AWS_*` environment variables into Docker. Keep unit tests and smoke runs free of live AWS calls.

## Running tests (`gtk test`)

When declared, `gtk test` installs job dependencies into `/tmp/gtk-python`. It adds your `source` directory to `PYTHONPATH` after `/tmp/gtk-python`. It then runs `python3 -m pytest -o cache_dir=/tmp/gtk-pytest-cache` in the Glue container, so no `.pytest_cache` is written on the host.

- **No extra args or flags first (`-v`, `-k ...`):** `gtk` prepends your configured `tests` directory.
- **A path first (`tests/test_orders.py`):** your path replaces `tests` to target a single file or test. The configured `tests` directory must still exist.

```bash
gtk test .
gtk test . -v -k "normalize" --maxfail=1
gtk test . tests/test_orders.py -q
```

## Running the job (`gtk run`)

When you run `gtk run`, `gtk`:

1. Installs dependencies into `/tmp/gtk-python` (when declared) using your host `pip.conf`, staged `file:` dependencies, and Glue constraints.
2. Passes `--JOB_NAME <project.name>` unless you supply `--JOB_NAME` yourself.
3. Runs `spark-submit` on your entry script under `/home/hadoop/workspace` and streams output live. It shuts down the PySpark driver JVM cleanly to avoid hangs and exits with your script's status code.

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

- If you omit `--worker-arch` on a host that differs from `tool.aws-glue-toolkit.worker-arch`, `gtk` prints a `Note:` to `stderr` before starting Docker. It reminds you to pass `--worker-arch <arch>` for worker parity.
- Cross-architecture runs need QEMU emulation or a matching host. On Apple Silicon, Rosetta can run `linux/amd64`. If emulation is missing, `gtk` fails with exit code `69` (no fallback to native).
- In CI, pass `--worker-arch x86_64` or `--worker-arch arm64` to match `pyproject.toml`. Changing `worker-arch` on Glue `6.0` will not fail a stale `--worker-arch` CI command.
- With Docker's classic image store (containerd disabled), pulling another architecture for a multi-arch tag overwrites the local tag reference. Omitting `--platform` then reuses that wrong-arch image under QEMU with a warning. Run `docker pull --platform linux/<arch> <image>` to restore your native image. With containerd enabled, keeping both architectures roughly doubles disk usage.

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
