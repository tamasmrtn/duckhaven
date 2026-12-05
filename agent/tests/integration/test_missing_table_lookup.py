"""A table that does not exist costs one Iceberg namespace listing, however many
namespaces the catalog holds (issue #598).

DuckDB looks for a "Did you mean" suggestion in up to `catalog_error_max_schemas`
schemas, and on an Iceberg catalog each is a `listTables` call. Clients probe for
tables that do not exist yet (dlt's `DESCRIBE` before its first load), so the
agent's connection limits the lookup to the schema the statement named. The calls
are counted from Polaris's own request metrics on its management port.
"""

from __future__ import annotations

import re

import duckdb
import httpx
import pytest
from testkit import polaris as dh_polaris

from agent.executor import runner

pytestmark = pytest.mark.integration

_EXTRA_NAMESPACES = 20
_LIST_TABLES = re.compile(
    r'^http_server_requests_seconds_count\{[^}]*method="GET"[^}]*'
    r'uri="/api/catalog/v1/\{prefix\}/namespaces/\{namespace\}/tables"[^}]*\} (\S+)$',
    re.MULTILINE,
)


def _list_tables_calls(polaris_base_url: str) -> float:
    metrics_url = dh_polaris.health_url(polaris_base_url).replace("/q/health", "/q/metrics")
    body = httpx.get(metrics_url, timeout=5.0).raise_for_status().text
    return sum(float(count) for count in _LIST_TABLES.findall(body))


@pytest.fixture
async def crowded_catalog(polaris_s3_catalog, polaris_base_url, polaris_creds):
    """The seeded catalog plus ``_EXTRA_NAMESPACES`` empty namespaces."""
    catalog, namespace = polaris_s3_catalog
    extra = [f"crowd_{i:02d}" for i in range(_EXTRA_NAMESPACES)]
    async with httpx.AsyncClient(base_url=polaris_base_url, timeout=15.0) as client:
        headers = {
            "Authorization": f"Bearer {await dh_polaris.access_token(client, polaris_creds)}",
            "Polaris-Realm": dh_polaris.REALM,
        }
        namespaces = f"{dh_polaris.CATALOG_API}/{catalog}/namespaces"
        for name in extra:
            response = await client.post(namespaces, headers=headers, json={"namespace": [name]})
            response.raise_for_status()
        try:
            yield catalog, namespace
        finally:
            for name in extra:
                await client.delete(f"{namespaces}/{name}", headers=headers)


async def test_a_missing_table_lists_only_the_namespace_it_names(
    crowded_catalog, polaris_base_url, polaris_creds
):
    catalog, namespace = crowded_catalog
    conn = runner.open_and_attach(
        catalogs=[
            {
                "slug": "lake",
                "kind": "iceberg_polaris",
                "polaris_name": catalog,
                "backend": {"kind": "object_store"},
                "default_schema": namespace,
            }
        ],
        active_catalog="lake",
        polaris={
            "endpoint": polaris_base_url,
            "client_id": polaris_creds[0],
            "client_secret": polaris_creds[1],
        },
        lock_config=True,
    )
    try:
        before = _list_tables_calls(polaris_base_url)
        with pytest.raises(duckdb.CatalogException, match='Did you mean "events"'):
            conn.execute(f'DESCRIBE lake."{namespace}".evnts')
        assert _list_tables_calls(polaris_base_url) - before <= 1
    finally:
        conn.close()
