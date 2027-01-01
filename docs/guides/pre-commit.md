# Pre-commit

Use [awesome-glue/pre-commit](https://github.com/awesome-glue/pre-commit) to sort `pyproject.toml` dependencies. It also catches broken Glue job configs before commit.

## `.pre-commit-config.yaml`

```yaml
repos:
  - repo: https://github.com/awesome-glue/pre-commit
    rev: v0.1.0
    hooks:
      - id: gtk-sort-deps
      - id: gtk-check-build
        additional_dependencies:
          - aws-glue-toolkit>=0.5.0
```

Install the hooks:

```bash
pre-commit install
```

## Available hooks

| Hook | Modifies files | What it checks |
| --- | :---: | --- |
| `gtk-sort-deps` | Yes | Sorts dependencies under `[project]` and `[tool.aws-glue-toolkit]` and preserves comments |
| `gtk-check-build` | No | Checks job config, Glue runtime version, and dependency resolution with `gtk build` |

## Notes

- Both hooks skip `pyproject.toml` files without `[tool.aws-glue-toolkit]`.
- `gtk-check-build` runs `gtk build --mode host` by default. Use a Python version that matches your Glue release.
- For native C or Rust sdists, skip `gtk-check-build` and build in your IaC pipeline with `--mode container`.
