# Quickstart

In about three minutes, you will create a minimal AWS Glue 5.0+ job, run its tests and entry script locally, and build its deployment zips.

## 1. Set up the job folder

Create a directory with a `pyproject.toml`, a `src/` folder for code, and a `tests/` folder for `pytest`:

- :lucide-folder: `my-glue-job/`
    - :lucide-file-text: `pyproject.toml`
    - :lucide-folder: `src/`
        - :lucide-file-code: `__main__.py`
        - :lucide-file-code: `transforms.py`
    - :lucide-folder: `tests/`
        - :lucide-file-code: `test_transforms.py`

=== "pyproject.toml"

    ```toml
    [project]
    name = "my-glue-job"
    version = "0.1.0"
    dependencies = ["pandas>=2", "pydantic>=2"]

    [tool.aws-glue-toolkit]
    glue-version = "6.0" # (1)!
    source = "src"
    script = "__main__.py"
    tests = "tests"
    ```

    1. Pick any bundled AWS Glue 5.0+ release from [Glue Runtimes](../reference/runtimes.md).

=== "src/\_\_main\_\_.py"

    ```python
    import sys
    from awsglue.utils import getResolvedOptions
    from transforms import normalize_name

    args = getResolvedOptions(sys.argv, ["JOB_NAME"])
    print(f"Running {normalize_name(args['JOB_NAME'])}")
    ```

=== "src/transforms.py"

    ```python
    def normalize_name(value: str) -> str:
        return value.strip().lower()
    ```

=== "tests/test_transforms.py"

    ```python
    from transforms import normalize_name


    def test_normalize_name() -> None:
        assert normalize_name("  Orders ETL ") == "orders etl"
    ```

## 2. Test, run, and build

Run these commands inside `my-glue-job/`. Docker is needed for `test`, `run`, and `build --mode container` (the matching Glue image downloads automatically on first use). Default `gtk build .` (`--mode host`) needs no Docker for pure-Python packages or matching Linux hosts.

```bash
cd my-glue-job

gtk test .                     # Runs pytest against tests/ inside Glue 6.0
gtk run .                      # Runs src/__main__.py with spark-submit inside Glue 6.0
gtk build . --mode container   # Writes both zip files next to pyproject.toml
```

## 3. Inspect what `gtk build` produced

`gtk build . --mode container` creates two archives ready to upload to S3:

<div class="grid cards" markdown>

-   :lucide-file-archive: **`my-glue-job-0.1.0.dependencies.zip`**

    ---

    Attach to `--extra-py-files`. Contains your helper Python files only — the entry script (`__main__.py`) is left out automatically:

    - :lucide-file-code: `transforms.py`

-   :lucide-package-check: **`my-glue-job-0.1.0.gluewheels.zip`**

    ---

    Attach to `--additional-python-modules`. Contains only the wheels that do not already match Glue 6.0:

    - :lucide-folder: `wheels/`
        - :lucide-file-text: `requirements.txt`
        - :lucide-package: `pydantic-*.whl`
        - :lucide-package: `pydantic_core-*.whl`
        - :lucide-package: `annotated_types-*.whl`
        - ...

</div>

!!! note "When `pandas` is omitted above"

    Any wheel matching Glue 6.0 (such as `pandas==2.3.3`, `numpy`, or `typing_extensions`) is omitted from `gluewheels.zip`. Direct dependencies are dropped from `constraints.txt`. So `"pandas>=2"` resolves the latest version on your index and is omitted only if it equals `2.3.3`. Pin `"pandas==2.3.3"` to guarantee omission, or `"pandas==2.2.3"` to bundle a different version (see [Glue Runtimes](../reference/runtimes.md)).
