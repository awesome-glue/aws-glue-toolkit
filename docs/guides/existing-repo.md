# Existing Repo

Start with `gtk build` in CI. Keep your current local Docker setup until you are ready to switch.

## 1. Add `[tool.aws-glue-toolkit]`

Add `[tool.aws-glue-toolkit]` to `pyproject.toml`. Copy direct packages from `requirements.txt` into `dependencies`:

```toml
[project]
name = "existing-job"
version = "0.1.0"
dependencies = ["pydantic>=2"]

[tool.aws-glue-toolkit]
glue-version = "6.0"
source = "src"
script = "main.py"
```

Put relative `file:` entries under `[tool.aws-glue-toolkit].dependencies`. See [Local libraries](../lifecycle/configure.md#local-libraries-file) and [Layout & hygiene](../lifecycle/configure.md#layout-hygiene).

## 2. Run `gtk build` with no install

```bash
uvx --python 3.13 aws-glue-toolkit build .   # AWS Glue 6.0 (Python 3.13)
uvx --python 3.11 aws-glue-toolkit build .   # AWS Glue 5.0 / 5.1 (Python 3.11)
```

Inspect both generated zip archives. Check `wheels/requirements.txt` inside `gluewheels.zip` to confirm expected packages and omitted Glue pins.

## 3. Adopt IaC packaging, then `test` and `run`

- Replace your packaging script with `gtk build` using [AWS CDK](cdk.md) or [Terraform](terraform.md).
- Run `gtk test .` locally and in [GitHub Actions](github-actions.md) if your tests do not call live AWS services.
- Run `gtk run .` for local `spark-submit` checks.
- Keep your existing Docker command for integration tests that need live AWS credentials or custom mounts. See [Comparison & Scope](../reference/comparison.md).
