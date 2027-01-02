# Terraform

Build artifacts with `gtk build` before `terraform apply`. Upload the script and both zip archives to S3 and expose their URIs as outputs.

## Upload artifacts and expose URIs

```hcl
locals {
  job_name    = "my-glue-job"
  job_version = "0.1.0"
  s3_prefix   = "glue/${local.job_name}"
  job_dir     = "${path.module}/${local.job_name}"
  artifacts = {
    script       = { src = "src/__main__.py", key = "__main__.py" }
    dependencies = { src = "${local.job_name}-${local.job_version}.dependencies.zip", key = "${local.job_name}-${local.job_version}.dependencies.zip" }
    gluewheels   = { src = "${local.job_name}-${local.job_version}.gluewheels.zip", key = "${local.job_name}-${local.job_version}.gluewheels.zip" }
  }
}

resource "aws_s3_object" "glue_artifacts" {
  for_each = local.artifacts
  bucket   = aws_s3_bucket.artifacts.id
  key      = "${local.s3_prefix}/${each.value.key}"
  source   = "${local.job_dir}/${each.value.src}"
  etag     = filemd5("${local.job_dir}/${each.value.src}")
}

output "glue_artifact_uris" {
  value = {
    script       = "s3://${aws_s3_bucket.artifacts.id}/${aws_s3_object.glue_artifacts["script"].key}"
    dependencies = "s3://${aws_s3_bucket.artifacts.id}/${aws_s3_object.glue_artifacts["dependencies"].key}"
    gluewheels   = "s3://${aws_s3_bucket.artifacts.id}/${aws_s3_object.glue_artifacts["gluewheels"].key}"
  }
}
```

Pass `script` to `script_location`, `dependencies` to `--extra-py-files`, and `gluewheels` to `--additional-python-modules`. See [Deploying to AWS Glue](../lifecycle/build-and-deploy.md#deploying-to-aws-glue).

## Notes

- Run `uvx --python 3.13 aws-glue-toolkit build my-glue-job` before `terraform plan` or `apply`. Use `--python 3.11` for Glue `5.0` or `5.1`.
- Use `--mode container` to compile C or Rust sdists without a compatible `manylinux` wheel.
