---
title: AWS Glue Toolkit
description: Build, run, and test AWS Glue 5.0+ jobs locally from a single pyproject.toml.
hide:
  - navigation
  - toc
  - path
  - footer
---

<p align="center" markdown="1">
![AWS Glue Toolkit](assets/toolkit-horizontal-color.svg#only-light){ width="440" }
![AWS Glue Toolkit](assets/toolkit-horizontal-dark.svg#only-dark){ width="440" }
</p>

<h1 align="center">Build, run, and test AWS Glue 5.0+ jobs locally.</h1>

---

## What it automates

AWS Glue Toolkit provides the `gtk` CLI for developing, testing, and packaging AWS Glue 5.0+ jobs in Python. Instead of maintaining custom shell scripts and manual Docker commands, it handles the repetitive setup for you:

- **One manifest:** Define job metadata, source layout, and dependencies in `pyproject.toml` without separate `requirements.txt` files or packaging scripts.
- **Glue runtime parity:** Applies preinstalled Glue pins as constraints for transitive packages, omits matching wheels from `gluewheels.zip`, and checks wheel compatibility.
- **Local Docker execution:** Runs `spark-submit` and `pytest` inside the official Glue image using your host pip configuration and local `file:` libraries.

## How to install

Requires **Python 3.11+**. Default `gtk build` runs without Docker; install [Docker](https://docs.docker.com/get-docker/) for `test`, `run`, and `build --mode container`.

=== "pip"

    ```bash
    pip install aws-glue-toolkit
    ```

=== "uv"

    ```bash
    uv tool install aws-glue-toolkit
    ```

=== "pipx"

    ```bash
    pipx install aws-glue-toolkit
    ```

## How it works

```mermaid
flowchart LR
  Configure --> Test --> Run --> Build --> Deploy
  Deploy -. "new version" .-> Configure
```

A typical Glue job lifecycle runs in five steps:

1. **Configure:** Declare job settings and dependencies once in `pyproject.toml`.
2. **Test:** Run `gtk test .` to execute `pytest` inside the Glue Docker image.
3. **Run:** Run `gtk run .` to smoke-test your entry script with `spark-submit`.
4. **Build:** Run `gtk build .` to create `dependencies.zip` and `gluewheels.zip`.
5. **Deploy:** Upload the entry script and both zips to S3, then attach them to your Glue job.

*For a new job version, dependency change, or Glue version, update `pyproject.toml` and repeat from step 1.*

## Where to go next

<div class="grid cards" markdown>

-   :lucide-rocket: **Quickstart**

    ---

    Test, run, and build your first job end to end.

    [Start in 3 minutes →](lifecycle/quickstart.md)

-   :lucide-settings: **Configure**

    ---

    Set up `pyproject.toml`, local `file:` libs, constraints, and private PyPI.

    [Configure a job →](lifecycle/configure.md)

-   :lucide-cpu: **Glue Runtimes**

    ---

    Check supported Glue releases, Spark/Python versions, Graviton, and pins.

    [Browse runtimes →](reference/runtimes.md)

</div>
