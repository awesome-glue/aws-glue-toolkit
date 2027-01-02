# AWS CDK

Bundle your job script and `gtk` zip archives during `cdk synth` or `cdk deploy`. Pass the resulting S3 URIs to your Glue job construct.

## Asset bundling (`local.tryBundle` + Docker fallback)

Use `s3Deployment.BucketDeployment` to bundle all three files once under one S3 prefix. This produces separate S3 URIs for `--extra-py-files` and `--additional-python-modules`.

```ts
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import * as cdk from "aws-cdk-lib";
import * as s3Deployment from "aws-cdk-lib/aws-s3-deployment";

const jobDir = path.join(__dirname, "my-glue-job");
const prefix = "my-glue-job-0.1.0";
const files = [
  ["src/__main__.py", "__main__.py"],
  [`${prefix}.dependencies.zip`, `${prefix}.dependencies.zip`],
  [`${prefix}.gluewheels.zip`, `${prefix}.gluewheels.zip`],
] as const;

const source = s3Deployment.Source.asset(jobDir, {
  bundling: {
    image: cdk.DockerImage.fromRegistry("python:3.13-slim"), // 3.11 for Glue 5.x
    command: [
      "sh",
      "-c",
      [
        "pip install --no-cache-dir aws-glue-toolkit",
        "gtk build . --mode host",
        `cp src/__main__.py ${prefix}.dependencies.zip ${prefix}.gluewheels.zip /asset-output/`,
      ].join(" && "),
    ],
    local: {
      tryBundle(outputDir: string): boolean {
        try {
          execFileSync("uvx", ["--python", "3.13", "aws-glue-toolkit", "build", "."], {
            cwd: jobDir,
            stdio: "inherit",
          });
          for (const [src, dest] of files) {
            fs.copyFileSync(path.join(jobDir, src), path.join(outputDir, dest));
          }
          return true;
        } catch {
          return false;
        }
      },
    },
  },
});

new s3Deployment.BucketDeployment(this, "GlueArtifacts", {
  sources: [source],
  destinationBucket: artifactsBucket,
  destinationKeyPrefix: "glue/my-glue-job",
});
```

Use these S3 URIs in your Glue job:

- **Script:** `s3://<bucket>/glue/my-glue-job/__main__.py`
- **`--extra-py-files`:** `s3://<bucket>/glue/my-glue-job/my-glue-job-0.1.0.dependencies.zip`
- **`--additional-python-modules`:** `s3://<bucket>/glue/my-glue-job/my-glue-job-0.1.0.gluewheels.zip`

## Native C or Rust sdists (`--mode container`)

Do not run `gtk build --mode container` inside CDK Docker bundling. It requires Docker-in-Docker. See [Host vs container builds](../lifecycle/build-and-deploy.md#host-vs-container-builds) for `--mode host` wheel limits.

For native sdists without a compatible `manylinux` wheel:

1. Run `gtk build my-glue-job --mode container` on the host before `cdk deploy`.
2. Pass the pre-built files to `s3Assets.Asset` with no `bundling` option.
