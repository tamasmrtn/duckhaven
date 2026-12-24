"""What an agent's credential for the bundled store can reach, asked of the store itself.

The scope of the DuckDB secret is only a promise by the client that holds it. These
check that the store refuses anything outside the catalog's own location, on the
version the stack pins.

Env-gated on POLARIS_S3_BUCKET (i.e. `make polaris-dev`), like the staging test.
"""

from __future__ import annotations

import os
import uuid

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from api.config import settings
from api.models.storage_backend import StorageBackend
from api.services.session_credentials import _agent_storage_block

pytestmark = pytest.mark.integration


@pytest.fixture
def store(monkeypatch):
    if not os.getenv("POLARIS_S3_BUCKET"):
        pytest.skip("POLARIS_S3_BUCKET not set; skipping scoped storage tests")
    endpoint = os.environ["POLARIS_S3_ENDPOINT"]
    bucket = os.environ["POLARIS_S3_BUCKET"].split("://", 1)[-1].strip("/")
    monkeypatch.setattr(settings, "s3_endpoint", endpoint)

    def client(key: str, secret: str, token: str | None = None):
        return boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=settings.s3_region,
            aws_access_key_id=key,
            aws_secret_access_key=secret,
            aws_session_token=token,
            config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
        )

    return client, bucket


@pytest.fixture
def catalogs(store):
    """A client holding catalog ``mine``'s credential, and an object in each of two catalogs."""
    client, bucket = store
    root = client(settings.s3_access_key, settings.s3_secret_key)
    base = f"scoped-{uuid.uuid4().hex[:8]}"
    # One name is the other's prefix: only the slash tells them apart.
    mine, other = f"{base}/mine/", f"{base}/mine2/"
    for prefix in (mine, other):
        root.put_object(Bucket=bucket, Key=f"{prefix}t/data.parquet", Body=b"rows")
    block = _agent_storage_block(
        StorageBackend(kind="object_store", root_uri=base), f"s3://{bucket}/{mine}"
    )
    agent = client(block["key_id"], block["secret"], block["session_token"])
    yield agent, root, bucket, mine, other
    for prefix in (mine, other):
        for item in root.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", []):
            root.delete_object(Bucket=bucket, Key=item["Key"])


def test_an_agent_can_do_all_a_catalog_needs_in_its_own_location(catalogs):
    agent, _, bucket, mine, _ = catalogs
    assert agent.get_object(Bucket=bucket, Key=f"{mine}t/data.parquet")["Body"].read() == b"rows"
    listed = agent.list_objects_v2(Bucket=bucket, Prefix=f"{mine}t/")["Contents"]
    assert [item["Key"] for item in listed] == [f"{mine}t/data.parquet"]

    key = f"{mine}t/big.parquet"
    upload = agent.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]
    part = agent.upload_part(
        Bucket=bucket, Key=key, UploadId=upload, PartNumber=1, Body=b"x" * 5_300_000
    )
    agent.complete_multipart_upload(
        Bucket=bucket,
        Key=key,
        UploadId=upload,
        MultipartUpload={"Parts": [{"ETag": part["ETag"], "PartNumber": 1}]},
    )
    agent.delete_object(Bucket=bucket, Key=key)


@pytest.mark.parametrize(
    "attempt",
    [
        lambda s3, b, mine, other: s3.get_object(Bucket=b, Key=f"{other}t/data.parquet"),
        lambda s3, b, mine, other: s3.put_object(Bucket=b, Key=f"{other}t/new", Body=b""),
        lambda s3, b, mine, other: s3.delete_object(Bucket=b, Key=f"{other}t/data.parquet"),
        lambda s3, b, mine, other: s3.list_objects_v2(Bucket=b, Prefix=other),
        lambda s3, b, mine, other: s3.list_objects_v2(Bucket=b),
        lambda s3, b, mine, other: s3.copy_object(
            Bucket=b, Key=f"{mine}copy", CopySource=f"{b}/{other}t/data.parquet"
        ),
    ],
    ids=["read", "write", "delete", "list", "list-bucket", "copy-from"],
)
def test_the_store_refuses_an_agent_another_catalogs_location(catalogs, attempt):
    agent, root, bucket, mine, other = catalogs
    with pytest.raises(ClientError) as refused:
        attempt(agent, bucket, mine, other)
    assert refused.value.response["Error"]["Code"] == "AccessDenied"
    assert root.get_object(Bucket=bucket, Key=f"{other}t/data.parquet")["Body"].read() == b"rows"
