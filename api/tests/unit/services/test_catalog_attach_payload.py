"""The catalog descriptor both dispatch paths put on the wire.

Keeps the query and session paths from describing a catalog differently.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from api.config import settings
from api.models.catalog import KIND_DUCKLAKE, KIND_ICEBERG_POLARIS, Catalog
from api.models.storage_backend import StorageBackend
from api.models.user import Credential
from api.services.session_credentials import build_catalog_attach, reset_storage_cache
from duckhaven_shared.schemas import CatalogAttach


def _catalog(kind: str, slug: str = "raw") -> Catalog:
    cat = Catalog(
        slug=slug,
        name=slug,
        kind=kind,
        polaris_name=slug if kind == KIND_ICEBERG_POLARIS else None,
        metadata_schema=f"cat_{slug}" if kind == KIND_DUCKLAKE else None,
    )
    cat.id = uuid.uuid4()
    cat.storage_backend = StorageBackend(kind="object_store", name="bundled", root_uri="")
    if kind == KIND_DUCKLAKE:
        # Every DuckLake catalog has its own PostgreSQL login; there is no
        # deployment-wide password to fall back on.
        cat.ducklake_credential = Credential(kind="ducklake_role", token="per-catalog-pw")
    return cat


@pytest.fixture(autouse=True)
def _clean_cache():
    reset_storage_cache()
    yield
    reset_storage_cache()


@pytest.mark.asyncio
async def test_iceberg_carries_only_a_fallback_scoped_to_the_catalog():
    """Polaris vends the real credentials. The fallback covers the moment the
    Iceberg extension is replacing a table's vended secret, which aborted the agent
    (REPORT_RESULT_CACHE_V2.md, finding 1); scoped to the catalog, it reaches no
    other catalog's data."""
    entry = await build_catalog_attach(_catalog(KIND_ICEBERG_POLARIS))
    assert entry["kind"] == KIND_ICEBERG_POLARIS
    assert entry["polaris_name"] == "raw"
    assert "meta" not in entry
    assert entry["storage"]["type"] == "s3"
    assert entry["storage"]["scope"] == f"s3://{settings.s3_bucket}/raw/"


def _external_iceberg() -> Catalog:
    cat = _catalog(KIND_ICEBERG_POLARIS)
    cat.storage_backend = StorageBackend(
        kind="s3",
        name="ext",
        root_uri="s3://ext-bucket/lake",
        config={"role_arn": "arn:x", "region": "eu-west-1"},
    )
    return cat


@pytest.mark.asyncio
async def test_an_external_fallback_never_holds_up_dispatch(monkeypatch):
    """Minting an external credential is an STS round trip. The first dispatch goes
    without the fallback while it mints in the background; later ones carry it."""
    import api.services.session_credentials as sc

    minted: list[str] = []

    def fake_mint(backend, location):
        minted.append(location)
        return {"type": "s3", "scope": location}

    monkeypatch.setattr(sc, "build_storage_block", fake_mint)
    cat = _external_iceberg()

    first = await build_catalog_attach(cat)
    assert "storage" not in first
    await asyncio.gather(*sc._mints.values())

    second = await build_catalog_attach(cat)
    assert second["storage"] == {"type": "s3", "scope": "s3://ext-bucket/lake/raw/"}
    assert minted == ["s3://ext-bucket/lake/raw/"]


@pytest.mark.asyncio
async def test_a_backend_it_cannot_place_leaves_the_fallback_out():
    cat = _external_iceberg()
    cat.storage_backend.config = {"role_arn": "arn:x"}  # no region: the location cannot be built
    entry = await build_catalog_attach(cat)
    assert entry["polaris_name"] == "raw"
    assert "storage" not in entry


@pytest.mark.asyncio
async def test_a_failed_fallback_mint_leaves_the_fallback_out(monkeypatch):
    import api.services.session_credentials as sc

    def broken(backend, location):
        raise RuntimeError("sts unavailable")

    monkeypatch.setattr(sc, "build_storage_block", broken)
    cat = _external_iceberg()
    await build_catalog_attach(cat)
    await asyncio.gather(*sc._mints.values(), return_exceptions=True)
    assert "storage" not in await build_catalog_attach(cat)


@pytest.mark.asyncio
async def test_ducklake_carries_both_credentials_and_its_location():
    """DuckLake has no credential vendor, so both are minted here."""
    entry = await build_catalog_attach(_catalog(KIND_DUCKLAKE))

    assert entry["kind"] == KIND_DUCKLAKE
    assert entry["metadata_schema"] == "cat_raw"
    assert entry["data_path"].endswith("/raw/")
    # This catalog's own login, not a deployment-wide one: an agent serving
    # `raw` holds no credential that reaches any other catalog's metadata.
    assert entry["meta"]["user"] == "dl_raw"
    assert entry["meta"]["password"] == "per-catalog-pw"
    # Scoped per catalog: a workspace attaches every catalog to one connection.
    assert entry["storage"]["scope"] == entry["data_path"]


@pytest.mark.asyncio
async def test_two_catalogs_never_share_a_login():
    """The point of the per-catalog role: one compromised agent reaches one
    catalog's metadata, not every catalog's."""
    raw = await build_catalog_attach(_catalog(KIND_DUCKLAKE, "raw"))
    curated = await build_catalog_attach(_catalog(KIND_DUCKLAKE, "curated"))

    assert raw["meta"]["user"] != curated["meta"]["user"]


@pytest.mark.asyncio
async def test_a_ducklake_catalog_with_no_credential_refuses_rather_than_falls_back():
    """A fallback to a shared password would mean the isolation quietly did not
    hold for exactly the catalogs that predate it."""
    from api.services.catalog_backends import CatalogBackendUnavailable

    cat = _catalog(KIND_DUCKLAKE)
    cat.ducklake_credential = None

    with pytest.raises(CatalogBackendUnavailable, match="reconcile-roles"):
        await build_catalog_attach(cat)


@pytest.mark.asyncio
async def test_a_ducklake_catalog_never_claims_a_polaris_warehouse():
    """Sending None would make the agent run `ATTACH 'None' ... TYPE ICEBERG`."""
    entry = await build_catalog_attach(_catalog(KIND_DUCKLAKE))
    assert entry["polaris_name"] == ""


@pytest.mark.asyncio
async def test_the_session_path_sends_the_same_descriptor_as_a_query():
    """If these diverge again, DuckLake stops attaching in sessions silently."""
    from api.services.sql_sessions.service import _catalog_descriptors

    catalogs = [_catalog(KIND_ICEBERG_POLARIS, "ice"), _catalog(KIND_DUCKLAKE, "lake")]
    session_side = await _catalog_descriptors(catalogs)
    query_side = [await build_catalog_attach(c) for c in catalogs]
    assert session_side == query_side
    # And it is the DuckLake shape, not just two matching stubs.
    assert session_side[1]["kind"] == KIND_DUCKLAKE
    assert "meta" in session_side[1]


@pytest.mark.asyncio
async def test_external_credentials_are_minted_once_per_catalog(monkeypatch):
    """Per-query minting would put an STS call in front of every statement."""
    import boto3

    calls = {"n": 0}

    class _Sts:
        def assume_role(self, **kw):
            calls["n"] += 1
            return {
                "Credentials": {
                    "AccessKeyId": "a",
                    "SecretAccessKey": "b",
                    "SessionToken": "c",
                }
            }

    monkeypatch.setattr(boto3, "client", lambda *a, **k: _Sts())
    cat = _catalog(KIND_DUCKLAKE)
    cat.storage_backend = StorageBackend(
        kind="s3",
        name="corp",
        root_uri="s3://corp/lake",
        config={"role_arn": "arn:x", "region": "us-east-1"},
    )
    for _ in range(3):
        await build_catalog_attach(cat)
    assert calls["n"] == 1

    reset_storage_cache()
    await build_catalog_attach(cat)
    assert calls["n"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [KIND_ICEBERG_POLARIS, KIND_DUCKLAKE])
async def test_a_bundled_credential_is_minted_once_and_renewed_while_it_is_good(
    bundled_sts, monkeypatch, kind
):
    """No dispatch waits for a renewal: the one at hand is still good."""
    import api.services.session_credentials as sc

    now = [1_000_000.0]
    monkeypatch.setattr(sc.time, "time", lambda: now[0])
    cat = _catalog(kind)

    async def key() -> str:
        return (await build_catalog_attach(cat))["storage"]["key_id"]

    assert [await key() for _ in range(3)] == ["scoped-1"] * 3
    now[0] += 49 * 60
    assert await key() == "scoped-1"
    assert len(bundled_sts.requests) == 1

    now[0] += 2 * 60
    assert await key() == "scoped-1"
    await asyncio.gather(*sc._mints.values())
    assert await key() == "scoped-2"

    now[0] += 24 * 3600  # a catalog nobody used for a day
    assert await key() == "scoped-3"


@pytest.mark.asyncio
async def test_a_credential_handed_out_always_outlasts_the_longest_session(monkeypatch):
    import api.services.session_credentials as sc

    now = [1_000_000.0]
    monkeypatch.setattr(sc.time, "time", lambda: now[0])
    await build_catalog_attach(_catalog(KIND_DUCKLAKE))
    [vended] = sc._vended.values()
    expires = now[0] + sc._lifetime("object_store").total_seconds()
    assert vended.good_until + settings.sql_session_max_lifetime_s <= expires


@pytest.mark.asyncio
async def test_dispatches_that_need_a_new_credential_share_one_mint(bundled_sts):
    cat = _catalog(KIND_DUCKLAKE)
    entries = await asyncio.gather(*(build_catalog_attach(cat) for _ in range(5)))
    assert {e["storage"]["key_id"] for e in entries} == {"scoped-1"}


@pytest.mark.asyncio
async def test_a_moved_catalog_gets_a_credential_for_where_it_is_now(bundled_sts):
    cat = _catalog(KIND_DUCKLAKE)
    await build_catalog_attach(cat)
    cat.storage_backend = StorageBackend(kind="object_store", name="new", root_uri="moved")
    entry = await build_catalog_attach(cat)
    assert entry["storage"]["key_id"] == "scoped-2"
    assert "/moved/raw/*" in bundled_sts.requests[1]["Policy"]


@pytest.mark.asyncio
async def test_a_bundled_store_that_is_down_is_named(monkeypatch):
    """A DuckLake catalog cannot be read without it; an Iceberg one can."""
    import api.services.session_credentials as sc
    from api.services.catalog_backends import CatalogBackendUnavailable

    def down(**kwargs):
        raise ConnectionError("refused")

    monkeypatch.setattr(sc, "_sts_client", down)
    with pytest.raises(CatalogBackendUnavailable, match="storage credentials for catalog raw"):
        await build_catalog_attach(_catalog(KIND_DUCKLAKE))
    assert "storage" not in await build_catalog_attach(_catalog(KIND_ICEBERG_POLARIS))


@pytest.mark.asyncio
async def test_ducklake_carries_the_deployment_s_catalog_options():
    """The tuning settings reach the catalog."""
    original = (
        settings.ducklake_target_file_size_mb,
        settings.ducklake_data_inlining_row_limit,
    )
    settings.ducklake_target_file_size_mb = 256
    settings.ducklake_data_inlining_row_limit = 42
    try:
        entry = await build_catalog_attach(_catalog(KIND_DUCKLAKE))
    finally:
        (
            settings.ducklake_target_file_size_mb,
            settings.ducklake_data_inlining_row_limit,
        ) = original

    assert entry["options"] == {
        "target_file_size": "256MB",
        "data_inlining_row_limit": "42",
    }


@pytest.mark.asyncio
async def test_iceberg_carries_no_catalog_options():
    """They are DuckLake catalog options; Iceberg has no such concept."""
    entry = await build_catalog_attach(_catalog(KIND_ICEBERG_POLARIS))
    assert "options" not in entry


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [KIND_ICEBERG_POLARIS, KIND_DUCKLAKE])
async def test_every_descriptor_is_a_shared_catalog_attach(kind):
    """`CatalogAttach` is the wire shape both sides agree on (I5): a descriptor
    that stops matching it fails here, not on an agent."""
    entry = await build_catalog_attach(_catalog(kind))
    parsed = CatalogAttach.model_validate(entry)
    assert (parsed.slug, parsed.kind) == ("raw", kind)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("found", "create_format"),
    [
        (None, "1.0"),  # this attach creates it, or its format could not be read
        ("1.0", "1.0"),
        ("1.1", None),  # DuckLake refuses to attach one newer than the format asked for
    ],
)
async def test_a_new_ducklake_catalog_is_created_in_the_format_every_runtime_opens(
    monkeypatch, found, create_format
):
    async def catalog_format(_catalog):
        return found

    monkeypatch.setattr("api.services.catalog_backends.ducklake.catalog_format", catalog_format)
    entry = await build_catalog_attach(_catalog(KIND_DUCKLAKE))
    assert entry.get("create_format") == create_format
    assert CatalogAttach.model_validate(entry).create_format == create_format


@pytest.mark.asyncio
async def test_iceberg_has_no_format_to_create():
    assert "create_format" not in await build_catalog_attach(_catalog(KIND_ICEBERG_POLARIS))
