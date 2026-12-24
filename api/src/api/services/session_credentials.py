"""Per-session credential vending (the seam).

This centralizes what a session's held DuckDB connection uses to reach Polaris and
where a load may stage bulk Parquet. Today it vends the API's single shared Polaris
service principal — the same identity the agent used from its own config — but it
moves the **vend point to the API**, which is the hook a future per-principal
Polaris identity (and real STS-scoped staging credentials) plugs into. Governance
today rests on the API's per-statement authorization (``grants.assert_query_access``)
plus the ``catalog_grants`` ACL, not on the Polaris token's identity.

DuckLake has no credential vendor, so its catalog-database login and
object-store credential are minted here and travel only in the dispatch payload.

An agent never gets a store's own key: what it is sent is limited, by the store, to
one catalog's location (see ``_agent_storage_block``).

Deferred (env-gated integration tests): minting a distinct Polaris principal per
DuckHaven principal, and STS credentials for the staging prefix (staging scoping is
the unique prefix plus the statement policy that a ``COPY`` may only touch it).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from api.config import settings
from api.models import Catalog
from api.models.catalog import KIND_DUCKLAKE
from api.models.storage_backend import StorageBackend
from api.services.workspace import DEFAULT_SCHEMA, polaris_storage
from duckhaven_shared.runtimes import DUCKLAKE_CREATE_FORMAT

logger = logging.getLogger(__name__)

DUCKLAKE_CREDENTIAL_TTL = timedelta(hours=1)
# The longest the bundled store lets a scoped credential live.
MAX_BUNDLED_CREDENTIAL_TTL = timedelta(hours=12)
# The bundled store checks a role's form, not that it exists.
_BUNDLED_ROLE_ARN = "arn:aws:iam::000000000000:role/duckhaven-agent"


def build_polaris_block() -> dict[str, str]:
    """The Polaris connection block put in every frame that opens a connection
    (OPEN_SESSION, DISPATCH_QUERY, DISPATCH_BATCH) so the agent builds its iceberg
    SECRET from API-vended credentials rather than its own static config. The
    address is the one agents reach, not the control plane's own. (Same identity
    today — the future per-principal hook replaces this body.)"""
    return {
        "endpoint": settings.agent_polaris_base_url,
        "client_id": settings.polaris_client_id,
        "client_secret": settings.polaris_client_secret,
    }


def staging_uri_for(catalog: Catalog, session_id: uuid.UUID) -> str | None:
    """The scoped object-storage staging prefix for a session, under the active
    catalog's storage root: ``<base>/<segment>/<session_id>/``. Returns ``None``
    when the backend has no usable base location.

    The base comes from ``polaris_storage`` (not the raw ``root_uri``) so the
    bundled ``object_store`` backend — whose ``root_uri`` is a bucket-relative
    prefix label, not a real URI — resolves to a real ``s3://<bucket>[/<prefix>]``
    location that can be presigned. External backends' ``root_uri`` already carries
    a scheme, so their base is unchanged."""
    backend = catalog.storage_backend
    _, base, _ = polaris_storage(backend.kind, backend.root_uri or "", backend.config)
    base = base.rstrip("/")
    if not base:
        return None
    return f"{base}/{settings.sql_session_staging_prefix_segment}/{session_id}/"


def staging_prefixes(staging_uri: str | None) -> list[str]:
    """The prefixes the statement policy admits for COPY/read_* in this session."""
    return [staging_uri] if staging_uri else []


def ducklake_data_path(catalog: Catalog) -> str:
    """Where a DuckLake catalog's Parquet lives: ``<backend base>/<slug>/``.

    Via ``polaris_storage`` because the bundled backend's ``root_uri`` is a
    label, not a URI.
    """
    backend = catalog.storage_backend
    _, base, _ = polaris_storage(backend.kind, backend.root_uri or "", backend.config)
    base = base.rstrip("/")
    if not base:
        raise ValueError(f"Storage backend for catalog {catalog.slug} has no base location")
    return f"{base}/{catalog.slug}/"


def build_ducklake_meta_block(catalog: Catalog) -> dict[str, str | int]:
    """Postgres connection details an agent needs to reach a DuckLake catalog.

    The login is this catalog's own restricted role, so an agent serving one
    catalog holds no credential for another.
    """
    from api.services.catalog_backends.ducklake import agent_role_for, ducklake_role_password

    return {
        "host": settings.ducklake_agent_host,
        "port": settings.ducklake_agent_port,
        "database": settings.ducklake_agent_database,
        "user": agent_role_for(catalog.slug),
        "password": ducklake_role_password(catalog),
    }


def build_ducklake_options() -> dict[str, str]:
    """Catalog options DuckHaven owns, re-applied on every attach to prevent drift.

    Keep ``target_file_size`` in line with the advisor's ``target_file_bytes``,
    or small-file advice will be wrong.
    """
    return {
        "target_file_size": f"{settings.ducklake_target_file_size_mb}MB",
        "data_inlining_row_limit": str(settings.ducklake_data_inlining_row_limit),
    }


def build_storage_block(backend: StorageBackend, data_path: str) -> dict[str, object]:
    """Storage credentials for ``data_path``, for the control plane's own use.

    ``s3`` mints an STS ``AssumeRole`` limited to the path and ``adls_gen2`` a
    user-delegation SAS. ``object_store`` is the bundled store's own key, which a
    migration's server-side copy between two catalogs needs. An agent gets
    ``_agent_storage_block`` instead.
    """
    if backend.kind == "adls_gen2":
        return _adls_storage_block(data_path)
    return _s3_storage_block(backend, data_path)


def _agent_storage_block(backend: StorageBackend, data_path: str) -> dict[str, object]:
    """Storage credentials for ``data_path``, for an agent: never a store's own key."""
    block = build_storage_block(backend, data_path)
    if backend.kind != "object_store":
        return block

    from botocore.config import Config

    creds = _sts_client(
        endpoint_url=f"{'https' if block['use_ssl'] else 'http'}://{block['endpoint']}",
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        # A first use waits for this, so a store that is down has to fail quickly.
        config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2}),
    ).assume_role(
        RoleArn=_BUNDLED_ROLE_ARN,
        RoleSessionName="duckhaven-agent",
        DurationSeconds=int(_lifetime(backend.kind).total_seconds()),
        Policy=_session_policy(data_path),
    )["Credentials"]
    block.update(
        {
            "key_id": creds["AccessKeyId"],
            "secret": creds["SecretAccessKey"],
            "session_token": creds["SessionToken"],
        }
    )
    return block


def _session_policy(data_path: str, *, partition: str = "aws", kms: bool = False) -> str:
    """What a credential for ``data_path`` may do: work with the objects under it.

    A session policy only narrows what the role allows. ``kms`` keeps the role's own
    access to an encrypted bucket's key.
    """
    parsed = urlparse(data_path)
    bucket = f"arn:{partition}:s3:::{parsed.netloc}"
    prefix = parsed.path.lstrip("/")
    statements: list[dict[str, object]] = [
        {
            "Effect": "Allow",
            "Action": [
                "s3:GetObject",
                "s3:PutObject",
                "s3:DeleteObject",
                "s3:AbortMultipartUpload",
                "s3:ListMultipartUploadParts",
            ],
            "Resource": f"{bucket}/{prefix}*",
        },
        {
            "Effect": "Allow",
            "Action": "s3:ListBucket",
            "Resource": bucket,
            "Condition": {"StringLike": {"s3:prefix": f"{prefix}*"}},
        },
    ]
    if kms:
        statements.append(
            {
                "Effect": "Allow",
                "Action": ["kms:Decrypt", "kms:GenerateDataKey*"],
                "Resource": "*",
            }
        )
    # Compact: AWS counts the characters, and the bundled store puts them in the token.
    return json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))


_client_lock = threading.Lock()


def _sts_client(**kwargs):  # noqa: ANN003, ANN202 - boto3 untyped
    import boto3

    # boto3's shared session is not safe to create clients from in several threads.
    with _client_lock:
        return boto3.client("sts", **kwargs)


def _duckdb_endpoint(url: str) -> tuple[str, bool]:
    """Split an endpoint URL into DuckDB's ``(host[:port], use_ssl)`` form.

    An empty endpoint is real AWS, HTTPS.
    """
    if not url:
        return "", True
    parsed = urlparse(url)
    if not parsed.netloc:  # already bare, e.g. "objectstore:9000"
        return url, False
    return parsed.netloc, parsed.scheme == "https"


def _s3_storage_block(backend: StorageBackend, data_path: str) -> dict[str, object]:
    config = backend.config or {}
    block: dict[str, object] = {
        "type": "s3",
        "scope": data_path,
        "url_style": "path" if backend.kind == "object_store" else "vhost",
    }
    if backend.kind == "object_store":
        endpoint, use_ssl = _duckdb_endpoint(settings.s3_endpoint)
        block.update(
            {
                "key_id": settings.s3_access_key,
                "secret": settings.s3_secret_key,
                "session_token": "",
                "region": settings.s3_region,
                "endpoint": endpoint,
                "use_ssl": use_ssl,
            }
        )
        return block

    # External S3: assume the backend's role, for this path alone.
    role_arn = str(config["role_arn"])
    host = urlparse(config.get("endpoint") or "").hostname or ""
    assume_kwargs: dict[str, object] = {
        "RoleArn": role_arn,
        "RoleSessionName": f"dh-ducklake-{datetime.now(tz=UTC):%Y%m%d%H%M%S}",
        "DurationSeconds": int(DUCKLAKE_CREDENTIAL_TTL.total_seconds()),
        "Policy": _session_policy(
            data_path,
            partition=role_arn.partition(":")[2].partition(":")[0] or "aws",
            # Another store may refuse a policy that names an action it does not have.
            kms=not host or ".amazonaws.com" in host,
        ),
    }
    if config.get("external_id"):
        assume_kwargs["ExternalId"] = config["external_id"]
    creds = _sts_client().assume_role(**assume_kwargs)["Credentials"]
    endpoint, use_ssl = _duckdb_endpoint(config.get("endpoint") or "")
    block.update(
        {
            "key_id": creds["AccessKeyId"],
            "secret": creds["SecretAccessKey"],
            "session_token": creds["SessionToken"],
            "region": config.get("region") or settings.s3_region,
            "endpoint": endpoint,
            "use_ssl": use_ssl,
        }
    )
    if config.get("path_style_access"):
        block["url_style"] = "path"
    return block


def _adls_storage_block(data_path: str) -> dict[str, object]:
    """A container-scoped user-delegation SAS: DuckLake writes blobs DuckHaven can't name ahead.

    The SAS reaches the whole container, so ``scope`` keeps the agent's secret to
    this catalog's own prefix, as the S3 blocks do.
    """
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import (
        BlobServiceClient,
        ContainerSasPermissions,
        generate_container_sas,
    )

    parsed = urlparse(data_path)
    container = parsed.username or parsed.netloc.split("@")[0]
    account_host = parsed.hostname or ""
    account = account_host.split(".", 1)[0]
    account_url = f"https://{account_host.replace('.dfs.', '.blob.')}"

    start = datetime.now(tz=UTC) - timedelta(minutes=1)  # clock-skew slack
    expiry = datetime.now(tz=UTC) + DUCKLAKE_CREDENTIAL_TTL
    service = BlobServiceClient(account_url, credential=DefaultAzureCredential())
    delegation_key = service.get_user_delegation_key(key_start_time=start, key_expiry_time=expiry)
    sas = generate_container_sas(
        account_name=account,
        container_name=container,
        user_delegation_key=delegation_key,
        permission=ContainerSasPermissions(
            read=True, write=True, create=True, delete=True, list=True
        ),
        start=start,
        expiry=expiry,
    )
    return {
        "type": "azure",
        "scope": data_path,
        "account_name": account,
        "connection_string": f"BlobEndpoint={account_url};SharedAccessSignature={sas}",
    }


@dataclass(frozen=True)
class _Vended:
    block: dict[str, object]
    #: Wall-clock, as the credential's own expiry is: a monotonic clock stops while
    #: a host sleeps.
    refresh_at: float
    good_until: float


# By catalog and location, which a migration changes.
_vended: dict[tuple[uuid.UUID, str], _Vended] = {}
_mints: dict[tuple[uuid.UUID, str], asyncio.Task[dict[str, object]]] = {}
# How long before a credential stops being handed out its successor is minted.
_REFRESH_AHEAD_S = 600.0


def _lifetime(kind: str) -> timedelta:
    """How long an agent's credential for a store of this kind lives.

    A session keeps the one it was opened with, so the bundled store's covers the
    longest session. An external role or SAS is held to an hour.
    """
    if kind != "object_store":
        return DUCKLAKE_CREDENTIAL_TTL
    session = timedelta(seconds=settings.sql_session_max_lifetime_s)
    return min(session + timedelta(hours=1), MAX_BUNDLED_CREDENTIAL_TTL)


def _handed_out_for(kind: str) -> float:
    """How long after minting a credential may still be handed out, in seconds."""
    lifetime = _lifetime(kind).total_seconds()
    if kind != "object_store":
        return lifetime - 600  # so a query cannot lose it mid-scan
    # Until it would no longer outlast a session opened with it.
    return max(lifetime - settings.sql_session_max_lifetime_s, 2 * _REFRESH_AHEAD_S)


def reset_storage_cache() -> None:
    """Drop every cached credential."""
    _vended.clear()
    _mints.clear()


async def _storage_block(
    catalog: Catalog, location: str, *, wait: bool
) -> dict[str, object] | None:
    """The agents' credential for a catalog's location.

    One at hand is returned at once, and renewed in the background near its end, so a
    dispatch waits for a mint only on a catalog's first use after a while. Without
    ``wait`` it does not wait then either, and gets None.
    """
    vended = _vended.get((catalog.id, location))
    now = time.time()
    if vended is not None and now < vended.good_until:
        if now >= vended.refresh_at:
            _start_mint(catalog, location)
        return vended.block
    mint = _start_mint(catalog, location)
    if not wait:
        return None
    try:
        # Shielded: others may be waiting for the same mint.
        return await asyncio.shield(mint)
    except Exception as exc:
        from api.services.catalog_backends import CatalogBackendUnavailable

        raise CatalogBackendUnavailable(
            f"Could not get storage credentials for catalog {catalog.slug}: {exc}"
        ) from exc


def _start_mint(catalog: Catalog, location: str) -> asyncio.Task[dict[str, object]]:
    """Mint a credential, or join the mint already under way."""
    key = (catalog.id, location)
    if (running := _mints.get(key)) is not None:
        return running
    # A detached copy: the ORM row may be expired by the time the thread reads it.
    source = catalog.storage_backend
    backend = StorageBackend(kind=source.kind, config=dict(source.config or {}))

    async def mint() -> dict[str, object]:
        try:
            started = time.time()
            block = await asyncio.to_thread(_agent_storage_block, backend, location)
            good_until = started + _handed_out_for(backend.kind)
            _vended[key] = _Vended(block, good_until - _REFRESH_AHEAD_S, good_until)
            return block
        finally:
            _mints.pop(key, None)

    def report(task: asyncio.Task[dict[str, object]]) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.warning("Could not mint storage credentials for catalog %s: %s", key[0], exc)

    task = _mints[key] = asyncio.get_running_loop().create_task(mint())
    task.add_done_callback(report)
    return task


def iceberg_location(catalog: Catalog) -> str:
    """Where an Iceberg catalog's tables live: ``<backend base>/<polaris name>/``,
    the base location `ensure_polaris_catalog` gives the Polaris catalog."""
    backend = catalog.storage_backend
    _, base, _ = polaris_storage(backend.kind, backend.root_uri or "", backend.config)
    base = base.rstrip("/")
    if not base or not catalog.polaris_name:
        raise ValueError(f"Iceberg catalog {catalog.slug} has no storage location")
    return f"{base}/{catalog.polaris_name}/"


async def _iceberg_fallback_storage(catalog: Catalog) -> dict[str, object] | None:
    """A storage credential for an Iceberg catalog's whole location, or None.

    The agent reads Iceberg tables with credentials Polaris vends per table, which
    the Iceberg extension keeps in a secret it *replaces* every time a statement
    binds that table. A statement that reads a table twice (TPC-H q18's
    `lineitem`, q07's `nation`) replaces it while the first scan may already be
    reading manifests, and a read that lands in the gap finds no secret, goes to
    the default S3 endpoint, and fails on a DuckDB thread nothing catches: the
    agent process aborts. This secret, scoped to the catalog (shorter than the
    vended one's table scope, so it never wins while that exists), is what such a
    read finds instead. The agent can already obtain any table's credentials
    through Polaris, so it grants nothing new.

    A first use waits for the bundled store, which mints in milliseconds. It never
    waits for an external store, leaving that dispatch without a fallback rather
    than slower.
    """
    try:
        return await _storage_block(
            catalog,
            iceberg_location(catalog),
            wait=catalog.storage_backend.kind == "object_store",
        )
    except Exception:  # noqa: BLE001 - the fallback must never fail a dispatch
        return None


async def build_catalog_attach(catalog: Catalog) -> dict[str, object]:
    """Everything an agent needs to ATTACH one catalog, for both dispatch paths.

    Iceberg entries carry only a fallback storage block (Polaris vends the real
    credentials; see `_iceberg_fallback_storage`); DuckLake entries carry a
    Postgres block and a scoped storage block.
    """
    entry: dict[str, object] = {
        "slug": catalog.slug,
        "kind": catalog.kind,
        "polaris_name": catalog.polaris_name or "",
        "backend": {
            "kind": catalog.storage_backend.kind,
            "root_uri": catalog.storage_backend.root_uri,
        },
        "default_schema": DEFAULT_SCHEMA,
    }
    if catalog.kind != KIND_DUCKLAKE:
        if (fallback := await _iceberg_fallback_storage(catalog)) is not None:
            entry["storage"] = fallback
        return entry

    from api.services.catalog_backends.ducklake import catalog_format

    data_path = ducklake_data_path(catalog)
    entry.update(
        {
            "data_path": data_path,
            "metadata_schema": catalog.metadata_schema,
            "meta": build_ducklake_meta_block(catalog),
            "options": build_ducklake_options(),
            "storage": await _storage_block(catalog, data_path, wait=True),
        }
    )
    # What to create it in, should this be its first attach. Left out only for a
    # catalog known to be in another format, which DuckLake would refuse to attach.
    # A known 1.0 catalog gets it too: the descriptor can outlive the metadata it
    # was made from, in a held session or across a restore.
    if await catalog_format(catalog) in (None, DUCKLAKE_CREATE_FORMAT):
        entry["create_format"] = DUCKLAKE_CREATE_FORMAT
    return entry
