# Glue Runtimes

Bundled AWS Glue 5.0+ release metadata used by `gtk` for Docker images, wheel platform checks, `pip` constraints, and `gluewheels.zip` omissions.

## Supported releases

| Glue | Spark | Python | Scala | Iceberg | Delta Lake | Hudi |
| --- | --- | --- | --- | --- | --- | --- |
| **6.0** | 4.1.1 | 3.13 | 2.13.17 | 1.11.0 | 4.2.0 | 1.1.1 |
| **5.1** | 3.5.6 | 3.11 | 2.12.18 | 1.10.0 | 3.3.2 | 1.0.2 |
| **5.0** | 3.5.4 | 3.11 | 2.12.18 | 1.7.1 | 3.3.0 | 0.15.0 |

## Docker images & platforms

| Glue | Docker image (multi-arch) | Default arch | Supported arches | `glibc` | Compatible wheel tags (`manylinux`, `glibc <= 2.34`) |
| --- | --- | --- | --- | --- | --- |
| **6.0** | `public.ecr.aws/glue/aws-glue-libs:6.0` | `x86_64` | `x86_64`, `arm64` | `2.34` | `x86_64`: `manylinux_2_34_x86_64` through `manylinux_2_17_x86_64`, `manylinux2014_x86_64`, `manylinux2010_x86_64`, `manylinux1_x86_64`<br>`arm64`: `manylinux_2_34_aarch64` through `manylinux_2_17_aarch64`, `manylinux2014_aarch64` |
| **5.1** | `public.ecr.aws/glue/aws-glue-libs:5.1` | `x86_64` | `x86_64` | `2.34` | `manylinux_2_34_x86_64` through `manylinux_2_17_x86_64`, `manylinux2014_x86_64`, `manylinux2010_x86_64`, `manylinux1_x86_64` |
| **5.0** | `public.ecr.aws/glue/aws-glue-libs:5` | `x86_64` | `x86_64` | `2.34` | `manylinux_2_34_x86_64` through `manylinux_2_17_x86_64`, `manylinux2014_x86_64`, `manylinux2010_x86_64`, `manylinux1_x86_64` |

`x86_64` maps to Docker `linux/amd64` and wheel arch `x86_64`; `arm64` (Glue `.GRAVITON` workers) maps to Docker `linux/arm64` and wheel arch `aarch64`.

## Preinstalled Python packages

If a built wheel matches the exact version for your target release (case-insensitive, `-` and `_` normalized per PEP 503), `gtk build` omits it from `gluewheels.zip`.

| Package | 6.0 | 5.1 | 5.0 |
| --- | --- | --- | --- |
| `aiobotocore` | 3.4.0 | 2.25.1 | 2.13.1 |
| `aiohappyeyeballs` | 2.6.1 | 2.6.1 | 2.3.5 |
| `aiohttp` | 3.13.5 | 3.13.2 | 3.10.1 |
| `aioitertools` | 0.13.0 | 0.12.0 | 0.11.0 |
| `aiosignal` | 1.4.0 | 1.4.0 | 1.3.1 |
| `appdirs` | 1.4.4 | 1.4.4 | 1.4.4 |
| `attrs` | 26.1.0 | 25.4.0 | 24.2.0 |
| `boto3` | 1.42.84 | 1.40.61 | 1.34.131 |
| `botocore` | 1.42.84 | 1.40.61 | 1.34.131 |
| `certifi` | 2026.2.25 | 2025.10.5 | 2024.7.4 |
| `charset-normalizer` | 3.4.7 | 3.4.4 | 3.3.2 |
| `choreographer` | 1.2.1 | 1.2.0 | — |
| `contourpy` | 1.3.3 | 1.3.3 | 1.2.1 |
| `cycler` | 0.12.1 | 0.12.1 | 0.12.1 |
| `distlib` | 0.4.0 | 0.4.0 | — |
| `filelock` | 3.25.2 | 3.20.0 | — |
| `fonttools` | 4.62.1 | 4.60.1 | 4.53.1 |
| `frozenlist` | 1.8.0 | 1.8.0 | 1.4.1 |
| `fsspec` | 2026.3.0 | 2025.10.0 | 2024.6.1 |
| `googleapis-common-protos` | 1.75.0 | — | — |
| `grpcio` | 1.81.0 | — | — |
| `grpcio-status` | 1.81.0 | — | — |
| `idna` | 3.11 | 3.11 | 2.10 |
| `iniconfig` | 2.3.0 | 2.3.0 | — |
| `jmespath` | 1.1.0 | 1.0.1 | 0.10.0 |
| `kaleido` | 1.2.0 | 1.2.0 | 0.2.1 |
| `kiwisolver` | 1.5.0 | 1.4.9 | 1.4.5 |
| `logistro` | 2.0.1 | 2.0.1 | — |
| `matplotlib` | 3.10.8 | 3.10.7 | 3.9.0 |
| `multidict` | 6.7.1 | 6.7.0 | 6.0.5 |
| `narwhals` | 2.19.0 | 2.10.2 | — |
| `numpy` | 2.4.4 | 2.3.4 | 1.26.4 |
| `orjson` | 3.11.8 | 3.11.4 | — |
| `packaging` | 26.0 | 25.0 | 24.1 |
| `pandas` | 2.3.3 | 2.3.3 | 2.2.2 |
| `pillow` | 12.2.0 | 12.0.0 | 10.4.0 |
| `pip` | 24.0 | 24.0 | 23.0.1 |
| `platformdirs` | 4.9.6 | 4.5.0 | — |
| `plotly` | 6.7.0 | 6.4.0 | 5.23.0 |
| `pluggy` | 1.6.0 | 1.6.0 | — |
| `propcache` | 0.4.1 | 0.4.1 | — |
| `protobuf` | 7.35.0 | — | — |
| `pyarrow` | 23.0.1 | 22.0.0 | 17.0.0 |
| `Pygments` | 2.20.0 | 2.19.2 | — |
| `pyparsing` | 3.3.2 | 3.2.5 | 3.1.2 |
| `pytest` | 9.0.3 | 8.4.2 | — |
| `pytest-timeout` | 2.4.0 | 2.4.0 | — |
| `python-dateutil` | 2.9.0.post0 | 2.9.0.post0 | 2.9.0.post0 |
| `python-discovery` | 1.2.2 | — | — |
| `pytz` | 2026.1.post1 | 2025.2 | 2024.1 |
| `PyYAML` | 6.0.3 | — | — |
| `requests` | 2.33.1 | 2.32.5 | 2.32.2 |
| `s3fs` | 2026.3.0 | 2025.10.0 | 2024.6.1 |
| `s3transfer` | 0.16.0 | 0.14.0 | 0.10.2 |
| `seaborn` | 0.13.2 | 0.13.2 | 0.13.2 |
| `setuptools` | 79.0.1 | 79.0.1 | 59.6.0 |
| `simplejson` | 3.20.2 | 3.20.2 | — |
| `six` | 1.17.0 | 1.17.0 | 1.16.0 |
| `tenacity` | 9.1.2 | 9.1.2 | 9.0.0 |
| `typing_extensions` | 4.15.0 | 4.15.0 | — |
| `tzdata` | 2026.1 | 2025.2 | 2024.1 |
| `urllib3` | 2.6.3 | 2.5.0 | 1.25.10 |
| `uv` | 0.11.6 | 0.9.7 | — |
| `virtualenv` | 21.2.1 | 20.35.4 | 20.4.0 |
| `wrapt` | 2.1.2 | 1.17.3 | 1.16.0 |
| `yarl` | 1.23.0 | 1.22.0 | 1.9.4 |
| `zstandard` | 0.25.0 | — | — |
