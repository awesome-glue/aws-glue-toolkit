# Contributing

Thank you for your interest in AWS Glue Toolkit. This guide covers local setup and the change workflow. It also describes what to expect when you open a pull request.

## Prerequisites

- Python 3.11+
- [Docker](https://docs.docker.com/get-docker/) (to run `gtk` against a sample job on your machine)
- [uv](https://docs.astral.sh/uv/) (dependency and environment management)
- [just](https://github.com/casey/just) (optional; wraps common development commands)

## Setup

From the repository root:

```bash
just init
```

`just init` installs the project Python version, syncs development dependencies, and installs pre-commit hooks.

If you do not use `just`, run:

```bash
uv python install
uv sync --group dev
uv run pre-commit install
```

## Architecture

Review the layout below before you change code. The package separates pure domain helpers from thin subprocess and filesystem shells across 6 functional modules:

- `config.py` — load job `pyproject.toml` and bundled per-version Glue runtime
  metadata (leaf module).
- `deps.py` — Docker-free PEP 508 parsing, host `file:` resolution, pin policy,
  and temporary `pip_workspace` staging.
- `build.py` — pure wheel portability/omit checks plus zip packaging, host pip
  bundling, and handoff to `docker.build_wheels_in_container` (holds both pure
  helpers and thin subprocess shells).
- `docker.py` — container mount constants, container `file:` rewriting,
  `pip.conf` snapshotting, argv builders, `build_wheels_in_container`, `run`,
  and `run_tests` (holds both pure helpers and thin subprocess shells).
- `run_wrapper.py` — standalone `spark-submit` entry script mounted directly
  into the Glue container for `gtk run`.
- `cli.py` — Cyclopts CLI, plain-text stdout/stderr output, and data-driven
  exit-code mapping.

### Where to add code

1. Job config or bundled Glue runtime metadata → `config.py`.
2. PEP 508 validation, pin policy, or pip workspace staging → `deps.py`.
3. Zip artifact format or host wheel bundling → `build.py`.
4. Container mounts, argv builders, `pip.conf` snapshot, or Docker runs →
   `docker.py`.
5. In-container `spark-submit` entry for `gtk run` → `run_wrapper.py`.
6. CLI flags, plain-text output, or exit-code mapping → `cli.py`.

Keep business rules and data transforms in pure helpers. Keep subprocess calls, temp-directory setup, and exit-code mapping in shell functions.

## Stable interface

The stable interface is the **`gtk` command-line interface**. The README documents [commands](README.md#commands), [build artifacts](README.md#build-artifacts), and [exit codes](README.md#exit-codes). Run `gtk COMMAND --help` for flags.

## Making changes

1. Edit code under `src/aws_glue_toolkit/`.
2. Run lint and formatting checks across all files:

   ```bash
   just lint
   ```

3. If you changed user-facing behavior, update [README.md](README.md). For advanced or niche behavior that does not belong in the README, describe it in the commit message or pull request body.
4. Open a pull request with a small, focused diff.

## Code style

This project enforces strict code quality standards configured in `pyproject.toml`:
- **Line length:** 79 characters (PEP 8).
- **Docstrings:** Required on all modules, functions, classes, and public APIs (`pydocstyle` Google convention).
- **Typing:** Fully type-annotated (`mypy` and `pyright` strict modes).

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit subjects, for example:

```text
feat(runtime): add load_runtime
fix: correct wheel packaging for data files
docs: clarify GlueRuntimeMetadata in docstrings
```

## Pull requests

- Keep diffs focused on one concern.
- Ensure pre-commit passes before you request review.
- Use a [Conventional Commits](https://www.conventionalcommits.org/) subject line for the pull request title when possible.

## Code of conduct

Follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Security

Report security vulnerabilities through [SECURITY.md](SECURITY.md).
