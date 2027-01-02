# Graviton (`arm64`)

AWS Glue `6.0` supports `x86_64` and Graviton (`arm64`) workers. Set `worker-arch` to catch architecture mismatches before deployment.

## Configure `arm64` as the default

Set `worker-arch = "arm64"` in `pyproject.toml`. Glue `5.0` and `5.1` support `x86_64` only and fail with exit code `78` on `arm64`.

```toml
[project]
name = "orders-etl"
version = "0.1.0"
dependencies = ["orjson>=3"]

[tool.aws-glue-toolkit]
glue-version = "6.0"
worker-arch = "arm64"
source = "src"
script = "__main__.py"
```

## Run `test`, `run`, and `build` for `arm64`

```bash
gtk test . --worker-arch arm64
gtk run . --worker-arch arm64
gtk build . --worker-arch arm64
```

- **Apple Silicon:** Docker commands run `linux/arm64` natively without QEMU. Host `pip wheel` still builds `macosx_*_arm64` wheels, so use `--mode container` for native C or Rust extensions.
- **`x86_64` Linux hosts / CI:** Cross-architecture Docker runs require QEMU emulation. Without QEMU, Docker fails with exit code `69`. For pure-Python or `manylinux_*_aarch64` packages, run `gtk build --mode host --worker-arch arm64` with no Docker.

## Build both `x86_64` and `arm64` archives

`gtk build` always writes `{name}-{version}.gluewheels.zip` with no architecture suffix. Rename the first archive before you build the second:

```bash
gtk build . --worker-arch x86_64
mv orders-etl-0.1.0.gluewheels.zip orders-etl-0.1.0-x86_64.gluewheels.zip

gtk build . --worker-arch arm64
mv orders-etl-0.1.0.gluewheels.zip orders-etl-0.1.0-arm64.gluewheels.zip
```

See [Glue Runtimes](../reference/runtimes.md#docker-images-platforms) for supported `manylinux` `aarch64` tags.
