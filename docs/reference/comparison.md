# Comparison & Scope

How `gtk` compares with common AWS Glue workflows — where each option fits best, and what `gtk` intentionally does not do.

## How `gtk` compares

| Concern | Raw Docker + shell scripts | Glue Notebooks / Interactive Sessions | `gtk` |
| --- | --- | --- | --- |
| Project config | Separate scripts and `requirements.txt` | Per-session `%additional_python_modules` | One `pyproject.toml` |
| Automated local `pytest` | Custom container wiring | Not built for CI test suites | `gtk test .` |
| Docker required for build | Usually | N/A (cloud) | Optional (`--mode host` default) |
| Preinstalled Glue packages | Manual | Runtime-managed | Constrained & omitted automatically |
| Local `file:` libraries | Custom copy or mount scripts | Manual S3 upload | Copied without modifying host folders |
| Private PyPI (`pip.conf`) | Manual container setup | Separate network config | Filtered copy (host-local keys stripped) |
| Worker-arch parity & wheel checks | Manual `--platform` flags | Cloud-only | Tag check; `--mode container` & `--worker-arch` |
| Live AWS / IAM / S3 access | Manual (`-v ~/.aws`) | Built in | Not supported |
| Compute cost | Local | Billed per DPU-minute | Local |

## When to pick each

- **Glue Notebooks / Interactive Sessions:** exploring real S3 data, Glue Data Catalog, or VPC-only services with live IAM access.
- **Raw Docker + shell scripts:** you need custom Docker flags, mounts, or environment variables, or must support AWS Glue versions before 5.0.
- **`gtk`:** repeatable local `pytest`, script smoke runs, and Glue-ready zip archives for AWS Glue 5.0+ from a single `pyproject.toml`.

## What `gtk` does not do

- **No AWS deployment or IaC:** `gtk` produces local zip files only. Upload them to S3 and wire job parameters with your own CI/CD or IaC tool (see [Build & Deploy](../lifecycle/build-and-deploy.md#deploying-to-aws-glue)).
- **No AWS credential forwarding:** `gtk run` and `gtk test` do not mount `~/.aws` or pass `AWS_*` variables into Docker.
- **No custom Docker flags or mounts:** `gtk` runs a fixed `docker run` command with no extra `-e`, `-v`, or network flag passthrough.
- **No AWS Glue versions before 5.0:** `gtk` targets AWS Glue 5.0+ releases only (see [Glue Runtimes](runtimes.md)).
