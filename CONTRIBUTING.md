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

Review the layout below before you change code. The package separates pure domain helpers from thin subprocess and filesystem shells across 9 functional modules:

- `config.py` — load job `pyproject.toml` and bundled per-version Glue runtime metadata (leaf module).
- `dependencies.py` — PEP 508 parsing, `FileDependency` resolution (including `#subdirectory=`), Glue image pin policy, and shared error helpers (`DependencySpecError`, `PipError`).
- `wheels.py` — pure wheel policy, joint PEP 425 tag and `Requires-Python` checks, read-only wheel `METADATA` inspection, and pin partitioning.
- `pipconf.py` — host `pip.conf` snapshotting (sole `pip._internal` owner), host-local key filtering, and certificate staging.
- `workspace.py` — private temp dirs, local `file:` archive copying (`files/`), symlink validation, and `deps.tar` bundling.
- `build.py` — zip artifact packaging, host `pip` subprocess calls, source fallback, and handoff to `docker.build_wheels_in_container`.
- `docker.py` — container mount constants, manifest generation, exit-code translation, `build_wheels_in_container`, `run`, and `run_tests`.
- `container.py` — standalone entrypoint mounted directly into the Glue container for `deps.tar` extraction, `pip install`/`wheel`, `pytest`, and `spark-submit` (with Py4J driver shutdown).
- `cli.py` — Cyclopts CLI, plain-text stdout/stderr output, and data-driven exit-code mapping.

```mermaid
flowchart LR
    cli["cli.py"] --> build["build.py"]
    cli --> docker["docker.py"]
    build --> wheels["wheels.py"]
    build --> workspace["workspace.py"]
    build --> docker
    docker --> workspace
    workspace --> pipconf["pipconf.py"]
    docker -. "mounts" .-> container["container.py"]
```

*(Shared leaf/foundation modules `config.py` and `dependencies.py` are omitted from the diagram for clarity.)*

### Where to add code

1. Job config or bundled Glue runtime metadata → `config.py`.
2. PEP 508 validation, `file:` resolution, pin policy, or `PipError` → `dependencies.py`.
3. Wheel tag policy, `Requires-Python` checks, or pin partitioning → `wheels.py`.
4. Host `pip.conf` snapshot or cert path handling → `pipconf.py`.
5. Private temp dirs or local `file:` dep staging (`deps.tar`/`files/`) → `workspace.py`.
6. Zip artifact format or host `pip` wheel bundling → `build.py`.
7. Container launching, manifest generation, or exit-code mapping → `docker.py`.
8. In-container dependency setup, `pytest`, or `spark-submit` execution → `container.py`.
9. CLI flags, plain-text output, or exit-code mapping → `cli.py`.

Keep business rules and data transforms in pure helpers. Keep subprocess calls, temp-directory setup, and exit-code mapping in shell functions.

## Stable interface

The stable interface is the **`gtk` command-line interface**. The README documents [commands](README.md#commands), [build artifacts](README.md#build-artifacts), and [exit codes](README.md#exit-codes). Run `gtk COMMAND --help` for flags.

## Making changes

1. Edit code under `src/aws_glue_toolkit/` and add or update tests under `tests/`.
2. Run tests and lint/formatting checks:

   ```bash
   just test
   just lint
   ```

   If you do not use `just`, run `uv run --group dev pytest -v` and `uv run pre-commit run --all-files`. Docker tests are skipped by default; run them with `just test -m docker`.

3. If you changed user-facing behavior, update [README.md](README.md) and the affected pages under `docs/` (including [docs/reference/runtimes.md](docs/reference/runtimes.md) when adding a new Glue release). For advanced or niche behavior that does not belong in the docs, describe it in the commit message or pull request body.
4. Open a pull request with a small, focused diff.

## Code style

This project enforces strict code quality standards configured in `pyproject.toml`:
- **Line length:** 79 characters (PEP 8).
- **Docstrings:** Required on all modules, functions, classes, and public APIs (`pydocstyle` Google convention).
- **Typing:** Fully type-annotated (`mypy` and `pyright` strict modes).

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit subjects, for example:

```text
feat(config): add load_pyproject
fix: correct wheel packaging for data files
docs: clarify GlueRuntimeMetadata in docstrings
```

## Pull requests

- Keep diffs focused on one concern.
- Ensure tests and pre-commit pass before you request review.
- Use a [Conventional Commits](https://www.conventionalcommits.org/) subject line for the pull request title when possible.

## Code of conduct

Follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Security

Report security vulnerabilities through [SECURITY.md](SECURITY.md).
