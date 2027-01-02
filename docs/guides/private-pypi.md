# Private PyPI

All PEP 503 private indexes use the same `gtk` setup. Only credential retrieval differs.

`gtk` forwards host `pip.conf`, `PIP_*` environment variables, and `cert` or `client-cert` paths into Docker. See [Private PyPI](../lifecycle/configure.md#private-pypi) for the `pip.conf` format and the 8 stripped host-local keys.

!!! warning "No `~/.netrc` or OS keyring forwarding"
    `gtk` does not mount `~/.netrc` or call OS keyring helpers inside Docker. Pass credentials through `pip.conf` or `PIP_*` environment variables.

## 1. Static token or corporate CA

Use `PIP_EXTRA_INDEX_URL` for JFrog Artifactory, Sonatype Nexus, Azure Artifacts, GitLab Package Registry, `devpi`, `pypiserver`, and similar indexes:

```bash
export PIP_EXTRA_INDEX_URL="https://<user>:<token>@packages.internal.example/simple/"

gtk test .
gtk build . --mode container
```

For an internal TLS CA, configure `cert` or `client-cert` in host `pip.conf`. See [Private PyPI](../lifecycle/configure.md#private-pypi). Missing or unreadable cert paths fail with exit code `65`.

## 2. Short-lived tokens: AWS CodeArtifact

Fetch a token before you run `gtk`:

```bash
DOMAIN="my-domain"
OWNER="123456789012"
REPO="internal"

TOKEN="$(aws codeartifact get-authorization-token \
  --domain "$DOMAIN" \
  --domain-owner "$OWNER" \
  --query authorizationToken \
  --output text)"

ENDPOINT="$(aws codeartifact get-repository-endpoint \
  --domain "$DOMAIN" \
  --domain-owner "$OWNER" \
  --repository "$REPO" \
  --format pypi \
  --query repositoryEndpoint \
  --output text)"

export PIP_EXTRA_INDEX_URL="https://aws:${TOKEN}@${ENDPOINT#https://}simple/"

gtk test .
gtk build . --mode container
```

Use the same pattern for other short-lived token registries such as Google Artifact Registry.
