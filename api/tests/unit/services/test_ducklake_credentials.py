"""Credential vending for DuckLake catalogs.

DuckLake has no credential vendor; these pin what DuckHaven mints and its scope.
"""

from __future__ import annotations

import json

import pytest
from conftest import FakeSts

from api.config import settings
from api.models.catalog import KIND_DUCKLAKE, Catalog
from api.models.storage_backend import StorageBackend
from api.models.user import Credential
from api.services.session_credentials import (
    _agent_storage_block,
    _duckdb_endpoint,
    _session_policy,
    build_ducklake_meta_block,
    build_storage_block,
    ducklake_data_path,
)


def _catalog(slug: str, backend: StorageBackend) -> Catalog:
    cat = Catalog(slug=slug, name=slug, kind=KIND_DUCKLAKE, metadata_schema=f"cat_{slug}")
    cat.storage_backend = backend
    cat.ducklake_credential = Credential(kind="ducklake_role", token=f"pw-{slug}")
    return cat


def _bundled() -> StorageBackend:
    return StorageBackend(kind="object_store", name="bundled", root_uri="")


def test_data_path_is_scoped_per_catalog():
    """Two catalogs sharing a backend must never collide."""
    backend = _bundled()
    assert ducklake_data_path(_catalog("raw", backend)) == f"s3://{settings.s3_bucket}/raw/"
    assert ducklake_data_path(_catalog("curated", backend)) == f"s3://{settings.s3_bucket}/curated/"


def test_data_path_resolves_the_bundled_prefix_label():
    """The bundled root_uri is a bucket-relative label, resolved via polaris_storage."""
    backend = StorageBackend(kind="object_store", name="bundled", root_uri="lake")
    assert ducklake_data_path(_catalog("raw", backend)) == f"s3://{settings.s3_bucket}/lake/raw/"


def test_meta_block_vends_this_catalogs_own_role_not_the_owner():
    """The agent gets a login scoped to one catalog, never the control-plane one."""
    block = build_ducklake_meta_block(_catalog("raw", _bundled()))

    assert block["user"] == "dl_raw"
    assert block["password"] == "pw-raw"
    assert block["database"] == settings.ducklake_agent_database
    assert block["user"] != "duckhaven"
    # Must not leak the owner connection string.
    assert settings.ducklake_database_url not in str(block)


def test_each_catalog_vends_a_different_login():
    """Structural isolation: the denylist is no longer the only thing between
    an agent and another catalog's metadata."""
    raw = build_ducklake_meta_block(_catalog("raw", _bundled()))
    curated = build_ducklake_meta_block(_catalog("curated", _bundled()))

    assert raw["user"] != curated["user"]
    assert raw["password"] != curated["password"]


def test_bundled_storage_block_is_scoped_to_the_catalog_prefix():
    backend = _bundled()
    cat = _catalog("raw", backend)
    path = ducklake_data_path(cat)
    block = build_storage_block(backend, path)
    assert block["type"] == "s3"
    assert block["scope"] == path
    # The bundled store is not vhost-style S3.
    assert block["url_style"] == "path"
    assert block["key_id"] == settings.s3_access_key


def test_an_agents_bundled_block_is_a_credential_limited_to_the_catalog(bundled_sts):
    """An agent never holds the store's own key, which opens every catalog."""
    path = ducklake_data_path(_catalog("raw", _bundled()))

    block = _agent_storage_block(_bundled(), path)

    assert (block["key_id"], block["secret"]) == ("scoped-1", "secret-1")
    assert block["session_token"] == "token-1"
    assert block["scope"] == path
    [request] = bundled_sts.requests
    objects, listing = json.loads(request["Policy"])["Statement"]
    assert objects["Resource"] == f"arn:aws:s3:::{settings.s3_bucket}/raw/*"
    assert listing["Resource"] == f"arn:aws:s3:::{settings.s3_bucket}"
    assert listing["Condition"] == {"StringLike": {"s3:prefix": "raw/*"}}


@pytest.mark.parametrize(
    ("session_s", "credential_s"), [(14400, 18000), (39600, 43200), (86400, 43200)]
)
def test_a_bundled_credential_outlives_the_longest_session(
    bundled_sts, monkeypatch, session_s, credential_s
):
    """Up to 12 hours, the most the store allows."""
    monkeypatch.setattr(settings, "sql_session_max_lifetime_s", float(session_s))
    _agent_storage_block(_bundled(), "s3://warehouse/raw/")
    assert bundled_sts.requests[0]["DurationSeconds"] == credential_s


@pytest.mark.parametrize(
    ("config", "partition", "kms"),
    [
        ({"role_arn": "arn:aws-cn:iam::1:role/dh"}, "aws-cn", True),
        ({"role_arn": "arn:aws:iam::1:role/dh", "endpoint": "https://minio.example"}, "aws", False),
        (
            {
                "role_arn": "arn:aws:iam::1:role/dh",
                "endpoint": "https://bucket.vpce-1.s3.eu-west-1.vpce.amazonaws.com",
            },
            "aws",
            True,
        ),
    ],
)
def test_a_session_policy_fits_the_store_it_is_for(monkeypatch, config, partition, kms):
    import boto3

    sts = FakeSts()
    monkeypatch.setattr(boto3, "client", lambda *a, **k: sts)
    backend = StorageBackend(kind="s3", name="corp", root_uri="s3://corp/lake", config=config)
    build_storage_block(backend, "s3://corp/lake/raw/")
    policy = sts.requests[0]["Policy"]
    assert f"arn:{partition}:s3:::corp/lake/raw/*" in policy
    assert ("kms:Decrypt" in policy) is kms


def test_a_session_policy_stays_under_the_size_aws_takes():
    policy = _session_policy(f"s3://{'b' * 63}/{'p' * 500}/", kms=True)
    assert len(policy) < 2048


def test_bundled_endpoint_is_stripped_of_its_scheme():
    """DuckDB wants host[:port]; a URL is unreachable."""
    original = settings.s3_endpoint
    settings.s3_endpoint = "http://objectstore:9000"
    try:
        block = build_storage_block(_bundled(), "s3://warehouse/raw/")
        assert block["endpoint"] == "objectstore:9000"
        assert block["use_ssl"] is False
    finally:
        settings.s3_endpoint = original


def test_https_endpoint_turns_ssl_on():
    original = settings.s3_endpoint
    settings.s3_endpoint = "https://store.example.com"
    try:
        block = build_storage_block(_bundled(), "s3://warehouse/raw/")
        assert block["endpoint"] == "store.example.com"
        assert block["use_ssl"] is True
    finally:
        settings.s3_endpoint = original


def test_external_s3_assumes_the_backends_role(monkeypatch):
    """Short-lived credentials, via the same assume-role path as the staging presigner."""
    captured: dict = {}

    class _FakeSts:
        def assume_role(self, **kwargs):
            captured.update(kwargs)
            return {
                "Credentials": {
                    "AccessKeyId": "ASIA...",
                    "SecretAccessKey": "shh",
                    "SessionToken": "tok",
                }
            }

    import boto3

    monkeypatch.setattr(boto3, "client", lambda name, *a, **k: _FakeSts())

    backend = StorageBackend(
        kind="s3",
        name="corp",
        root_uri="s3://corp-bucket/lake",
        config={"role_arn": "arn:aws:iam::1:role/dh", "external_id": "xid", "region": "eu-west-1"},
    )
    block = build_storage_block(backend, "s3://corp-bucket/lake/raw/")
    assert captured["RoleArn"] == "arn:aws:iam::1:role/dh"
    assert captured["ExternalId"] == "xid"
    assert captured["DurationSeconds"] == 3600
    policy = json.loads(captured["Policy"])
    objects, listing, kms = policy["Statement"]
    assert objects["Resource"] == "arn:aws:s3:::corp-bucket/lake/raw/*"
    assert listing["Resource"] == "arn:aws:s3:::corp-bucket"
    assert listing["Condition"] == {"StringLike": {"s3:prefix": "lake/raw/*"}}
    assert kms["Action"] == ["kms:Decrypt", "kms:GenerateDataKey*"]
    assert block["session_token"] == "tok"
    assert block["region"] == "eu-west-1"
    assert block["scope"] == "s3://corp-bucket/lake/raw/"
    # vhost unless the backend asked for path style.
    assert block["url_style"] == "vhost"


def test_external_s3_honours_path_style_access(monkeypatch):
    import boto3

    monkeypatch.setattr(
        boto3,
        "client",
        lambda *a, **k: type(
            "S",
            (),
            {
                "assume_role": lambda self, **kw: {
                    "Credentials": {
                        "AccessKeyId": "a",
                        "SecretAccessKey": "b",
                        "SessionToken": "c",
                    }
                }
            },
        )(),
    )
    backend = StorageBackend(
        kind="s3",
        name="minio",
        root_uri="s3://b/lake",
        config={"role_arn": "arn:x", "region": "us-east-1", "path_style_access": True},
    )
    assert build_storage_block(backend, "s3://b/lake/raw/")["url_style"] == "path"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://objectstore:9000", ("objectstore:9000", False)),
        ("https://store.example.com", ("store.example.com", True)),
        ("http://localhost:4566", ("localhost:4566", False)),
        # Already bare, left alone.
        ("objectstore:9000", ("objectstore:9000", False)),
        # Empty means real AWS, HTTPS.
        ("", ("", True)),
    ],
)
def test_endpoint_is_reduced_to_what_duckdb_wants(url, expected):
    """A URL passed through unchanged makes DuckDB request `https://http://host/...`."""
    assert _duckdb_endpoint(url) == expected


def test_external_s3_with_a_custom_endpoint_is_usable(monkeypatch):
    """A custom endpoint (S3-compatible store, VPC endpoint, test double) must
    reach DuckDB in a form it accepts."""
    import boto3

    monkeypatch.setattr(
        boto3,
        "client",
        lambda *a, **k: type(
            "S",
            (),
            {
                "assume_role": lambda self, **kw: {
                    "Credentials": {
                        "AccessKeyId": "a",
                        "SecretAccessKey": "b",
                        "SessionToken": "c",
                    }
                }
            },
        )(),
    )
    backend = StorageBackend(
        kind="s3",
        name="localstack",
        root_uri="s3://bucket/lake",
        config={
            "role_arn": "arn:x",
            "region": "us-east-1",
            "endpoint": "http://localhost:4566",
            "path_style_access": True,
        },
    )
    block = build_storage_block(backend, "s3://bucket/lake/raw/")
    assert block["endpoint"] == "localhost:4566"
    assert block["use_ssl"] is False
    assert block["url_style"] == "path"


def test_real_aws_s3_stays_on_https(monkeypatch):
    """No endpoint means AWS; downgrading that to HTTP would be a regression."""
    import boto3

    class _Sts:
        def assume_role(self, **kw):
            return {
                "Credentials": {
                    "AccessKeyId": "a",
                    "SecretAccessKey": "b",
                    "SessionToken": "c",
                }
            }

    monkeypatch.setattr(boto3, "client", lambda *a, **k: _Sts())
    if True:
        backend = StorageBackend(
            kind="s3",
            name="aws",
            root_uri="s3://bucket/lake",
            config={"role_arn": "arn:x", "region": "eu-west-1"},
        )
        block = build_storage_block(backend, "s3://bucket/lake/raw/")
        assert block["endpoint"] == ""
        assert block["use_ssl"] is True


def test_adls_storage_block_is_scoped_to_the_catalog_prefix(monkeypatch):
    """The user-delegation SAS reaches the whole container, so the block carries
    the catalog's own prefix as its scope, as the S3 blocks do."""
    import azure.identity
    import azure.storage.blob

    class _FakeService:
        def __init__(self, account_url, credential):
            self.account_url = account_url

        def get_user_delegation_key(self, **kwargs):
            return object()

    monkeypatch.setattr(azure.identity, "DefaultAzureCredential", lambda: object())
    monkeypatch.setattr(azure.storage.blob, "BlobServiceClient", _FakeService)
    monkeypatch.setattr(azure.storage.blob, "generate_container_sas", lambda **kwargs: "sig")

    backend = StorageBackend(
        kind="adls_gen2", name="corp", root_uri="abfss://lake@acct.dfs.core.windows.net/dh"
    )
    path = "abfss://lake@acct.dfs.core.windows.net/dh/raw/"
    block = build_storage_block(backend, path)
    assert block["type"] == "azure"
    assert block["scope"] == path
    assert block["account_name"] == "acct"
    assert block["connection_string"] == (
        "BlobEndpoint=https://acct.blob.core.windows.net;SharedAccessSignature=sig"
    )
