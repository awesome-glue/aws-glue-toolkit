# GitHub Actions

Run `gtk test` on every pull request with `uvx`. Docker is preinstalled on `ubuntu-latest`.

## Recommended PR workflow

```yaml
name: Glue Job Tests

on:
  pull_request:
  push:
    branches: [main]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7

      - uses: astral-sh/setup-uv@v10.4.2
        with:
          python-version: "3.13" # Use "3.11" for Glue 5.0 / 5.1

      - name: Run tests in Glue image
        run: uvx aws-glue-toolkit test my-glue-job --worker-arch x86_64
```

Pass `--worker-arch` explicitly in CI. This keeps runs pinned to your target worker architecture. See [Test & Run](../lifecycle/test-and-run.md#-worker-arch-host-native-vs-glue-worker-architecture).

## Packaging and deployment

Keep artifact bundling and S3 uploads in your IaC layer. See [AWS CDK](cdk.md) and [Terraform](terraform.md).

If your IaC does not bundle during pull requests, add a `gtk build` check without uploading artifacts:

```yaml
      - name: Check Glue packaging
        run: uvx aws-glue-toolkit build my-glue-job --worker-arch x86_64
```
