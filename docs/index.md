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

- **One manifest:** Define job metadata, source layout, and dependencies once in `pyproject.toml` — no separate `requirements.txt` or packaging scripts.
- **Glue runtime parity:** Automatically respects preinstalled AWS Glue 5.0+ pins, omits matching wheels from `gluewheels.zip`, and checks platform tags.
- **Local Docker execution:** Runs `spark-submit` and `pytest` inside the official Glue image with your host `pip.conf` and local `file:` libraries.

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

1. **Configure:** Declare job settings and dependencies once in `pyproject.toml`.
2. **Test:** Run `gtk test .` to execute `pytest` inside the Glue Docker image.
3. **Run:** Run `gtk run .` to smoke-test your entry script with `spark-submit`.
4. **Build:** Run `gtk build .` to create `.dependencies.zip` and `.gluewheels.zip`.
5. **Deploy:** Upload the entry script and both zips to S3, then attach them to your Glue job.

*For a new job version, dependency change, or Glue version, update `pyproject.toml` and repeat from step 1.*

## Where to go next

<div class="grid cards" markdown>

-   :lucide-rocket: **Quickstart**

    ---

    Test, run, and build your first job end to end.

    [Start in 3 minutes →](quickstart.md)

-   :lucide-scale: **Comparison**

    ---

    Skip shell scripts and per-minute DPU bills.

    [Compare approaches →](comparison.md)

-   :lucide-link: **Dependencies**

    ---

    Use local `file:` libs, constraints, and private PyPI.

    [Manage dependencies →](configure.md#dependencies)

</div>
