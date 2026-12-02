"""Create, inside Floci, the AWS pieces `make aws-deploy ENV=dev` would create on real AWS.

Run by local/floci/up.sh. Safe to run again: everything is "create if missing, else leave alone",
except the Parameter Store values, which are rewritten so they always match this file.

What it creates, with the same names the CDK stacks in infra/ use:

  KMS        two encryption keys: one for the product's files, one for audit exports
  S3         marketing-ai-dev-<account>        uploads, runs, models (versioned, KMS-encrypted)
             marketing-ai-dev-<account>-audit  audit exports (Object Lock: cannot be deleted early)
  SNS        marketing-ai-dev-alerts           where the app sends "something went wrong" messages
  Secrets    marketing-ai/dev/app              the database address and the app's salts and key
  SSM        /marketing-ai/dev/*               every other setting, as infra/compute.py and
                                               infra/operations.py write them

**It refuses to touch real AWS.** It runs only when AWS_ENDPOINT_URL points at this computer, and
uses the dummy keys Floci accepts. The generated salts and key are never printed.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import sys
from typing import Any
from urllib.parse import urlparse

import boto3
from botocore.exceptions import ClientError

ENV = "dev"
REGION = os.environ.get("MARKETING_AI_AWS_REGION", "ap-south-1")
PRODUCT = "marketing-ai"
APP_PORT = os.environ.get("FLOCI_APP_PORT", "8002")
POSTGRES_PORT = os.environ.get("FLOCI_POSTGRES_PORT", "55434")
# The local Postgres container's address (local/floci/docker-compose.yml). On real AWS the database
# stack composes this from the RDS endpoint and its generated password.
POSTGRES_DSN = f"postgresql://marketing:marketing-local-only@127.0.0.1:{POSTGRES_PORT}/marketing"


def refuse_unless_local() -> str:
    endpoint = os.environ.get("AWS_ENDPOINT_URL", "")
    host = urlparse(endpoint).hostname or ""
    if host not in {"localhost", "127.0.0.1", "::1"}:
        sys.exit(
            "Refusing to run: AWS_ENDPOINT_URL must point at Floci on this computer "
            "(http://localhost:4566). This script never writes to real AWS."
        )
    return endpoint


def client(name: str) -> Any:
    return boto3.client(name, region_name=REGION)


def key_arn(alias: str, description: str) -> str:
    kms = client("kms")
    try:
        return str(kms.describe_key(KeyId=f"alias/{alias}")["KeyMetadata"]["Arn"])
    except ClientError:
        arn = str(kms.create_key(Description=description)["KeyMetadata"]["Arn"])
        kms.create_alias(AliasName=f"alias/{alias}", TargetKeyId=arn)
        return arn


def bucket(name: str, kms_key: str, *, object_lock: bool = False) -> None:
    s3 = client("s3")
    try:
        s3.head_bucket(Bucket=name)
    except ClientError:
        s3.create_bucket(
            Bucket=name,
            CreateBucketConfiguration={"LocationConstraint": REGION},
            ObjectLockEnabledForBucket=object_lock,
        )
    s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_encryption(
        Bucket=name,
        ServerSideEncryptionConfiguration={
            "Rules": [
                {
                    "ApplyServerSideEncryptionByDefault": {
                        "SSEAlgorithm": "aws:kms",
                        "KMSMasterKeyID": kms_key,
                    },
                    "BucketKeyEnabled": True,
                }
            ]
        },
    )
    s3.put_public_access_block(
        Bucket=name,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )


def fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def app_secret() -> None:
    """`marketing-ai/dev/app`. Salts and the key are made once and kept: changing them later breaks data."""
    sm = client("secretsmanager")
    name = f"{PRODUCT}/{ENV}/app"
    try:
        current = json.loads(sm.get_secret_value(SecretId=name)["SecretString"])
    except ClientError:
        current = None
    document = {
        "privacy_salt": secrets.token_urlsafe(32),
        "holdout_salt": secrets.token_urlsafe(32),
        "connections_key": fernet_key(),
        **(current or {}),
        "postgres_dsn": POSTGRES_DSN,
    }
    if current is None:
        sm.create_secret(Name=name, SecretString=json.dumps(document))
    elif document != current:
        sm.put_secret_value(SecretId=name, SecretString=json.dumps(document))


def parameters(values: dict[str, str]) -> None:
    ssm = client("ssm")
    for field, value in values.items():
        ssm.put_parameter(Name=f"/{PRODUCT}/{ENV}/{field}", Value=value, Type="String", Overwrite=True)


def main() -> None:
    endpoint = refuse_unless_local()
    account = str(client("sts").get_caller_identity()["Account"])
    artefacts = f"{PRODUCT}-{ENV}-{account}"
    audit = f"{artefacts}-audit"

    product_key = key_arn(f"{PRODUCT}-{ENV}", "Campaign Manager.ai files (Floci)")
    audit_key = key_arn(f"{PRODUCT}-{ENV}-audit", "Campaign Manager.ai audit exports (Floci)")
    bucket(artefacts, product_key)
    bucket(audit, audit_key, object_lock=True)
    topic = str(client("sns").create_topic(Name=f"{PRODUCT}-{ENV}-alerts")["TopicArn"])
    app_secret()

    # What infra/compute.py (deployment_parameters) and infra/operations.py (operations_parameters)
    # write, with four deliberate differences for a laptop, each marked LOCAL.
    parameters(
        {
            "aws_region": REGION,
            "storage_backend": "s3",
            "s3_bucket": artefacts,
            "s3_kms_key_id": product_key,
            "metadata_backend": "postgres",
            "postgres_schema": "marketing_ai",
            # LOCAL: training runs inside the app. Floci accepts SageMaker calls but does not run
            # the training container, so `sagemaker` here would start jobs that never finish.
            "job_backend": "thread",
            "llm_backend": "fake",
            "log_level": "INFO",
            "log_format": "json",
            "metrics_backend": "emf",
            "cors_origins": f"http://localhost:{APP_PORT}",
            # LOCAL: no load balancer in front, so the browser itself is the peer (deployed: 1).
            "trusted_proxy_hops": "0",
            "auth_mode": "local",
            "audit_export_bucket": audit,
            "audit_export_prefix": "audit",
            "audit_retention_days": "1",
            # LOCAL: schedules run inside the app. EventBridge in Floci stores schedules but has no
            # ECS task to start, so `eventbridge` here would never fire (deployed: eventbridge).
            "scheduler_backend": "local",
            "alert_backend": "sns",
            "alert_sns_topic_arn": topic,
            # LOCAL: the app's few files that are not yet in S3 (see README "Not deployable yet").
            "data_dir": "data/floci",
            "ui_layout": "campaigns",
            # Not prod, so one person may approve their own work, as in the laptop version.
            "allow_self_approval": "true",
        }
    )

    print(f"Floci ready at {endpoint} (account {account}, region {REGION})")
    print(f"  S3        s3://{artefacts}   s3://{audit}")
    print(f"  SNS       {topic}")
    print(f"  Secrets   {PRODUCT}/{ENV}/app  (values not shown)")
    print(f"  SSM       /{PRODUCT}/{ENV}/*")


if __name__ == "__main__":
    main()
