---
type: reference
---

# Catalog & storage settings

Settings for DuckLake catalogs, the system catalog, the maintenance advisor, lineage ageing and catalog storage
migrations.

The control plane reads these from the Compose stack's `.env`, and every one is optional. After changing one, apply it
with `docker compose up -d`. Agents read their own settings, in [Agent configuration](../agent-configuration.md).

## DuckLake

Available by default; see [Enable DuckLake](../../deployment/ducklake.md). An operator normally sets none of these —
they have working defaults for the bundled Compose stack. There is no agent password here: each catalog gets its own
PostgreSQL login, created by the API and stored with the catalog.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `DUCKLAKE_ENABLED` | `true` | `true`, `false` | Whether DuckLake can be chosen when creating a catalog. Set `false` to remove it from the dialog. Iceberg + Polaris remains the default *kind* either way, and existing catalogs are unaffected. |
| `DUCKLAKE_DATABASE_URL` | `postgresql+asyncpg://duckhaven:…@postgres:5432/ducklake` | A `postgresql+asyncpg://` URL | How the **API** reaches the catalog database, as the owner. The API uses it to create each catalog's metadata schema, grant on it, and read metadata back. Never given to agents. Its connection pool follows the same `DB_POOL_*` settings as the control-plane database, and it honours `DB_AUTH_MODE`. |
| `DUCKLAKE_AGENT_HOST` / `DUCKLAKE_AGENT_PORT` | `postgres` / `5432` | A host name and a port | How **agents** reach the catalog database. Set the host to an address reachable from the agent host when agents run elsewhere. |
| `DUCKLAKE_AGENT_DATABASE` | `ducklake` | A database name | Database holding the `ducklake_*` metadata schemas. |
| `DUCKLAKE_DATA_INLINING_ROW_LIMIT` | `10` | An integer | Rows below which a write is stored in the catalog database instead of a Parquet file, avoiding a tiny Parquet object per small insert. Applied to every DuckLake catalog when an agent attaches it, and only written when the catalog's stored value differs. |
| `DUCKLAKE_TARGET_FILE_SIZE_MB` | `512` | Whole megabytes | Target Parquet file size for inserts and compaction, applied to every DuckLake catalog when an agent attaches it (only written when the catalog's stored value differs). Keep it consistent with the maintenance advisor's `target_file_bytes` ([Maintenance advisor](#maintenance-advisor)): if the writer aims at one size and the advisor scores against another, every table looks fragmented. |

## System catalog

The read-only copy of DuckHaven's own records and of each catalog's schemas, tables and columns in the
`duckhaven_system` database, which people query in SQL as the [`duckhaven` catalog](../../querying/system-catalog.md);
see [Enable the system catalog database](../../deployment/system-catalog.md). The bundled Compose stack needs none of
these set, and [Azure with Terraform](../../deployment/azure-terraform.md#system-catalog) sets them itself.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `SYSTEM_CATALOG_ENABLED` | `true` | `true`, `false` | Whether the API fills the copy. Without its database the API logs a warning once and retries every publish interval; the audit log and History are unaffected either way. |
| `SYSTEM_CATALOG_DATABASE_URL` | `postgresql+asyncpg://duckhaven:…@postgres:5432/duckhaven_system` | A `postgresql+asyncpg://` URL | How the **API** reaches the database, as the owner. The login needs `CREATEROLE`, to create the reader login `dh_system_reader`. It honours `DB_AUTH_MODE`. |
| `SYSTEM_CATALOG_PUBLISH_INTERVAL_S` | `10` | A number of seconds > 0 | Seconds between copies. One replica copies at a time; while more is waiting than one copy takes, the next starts at once. |
| `SYSTEM_CATALOG_QUERY_HISTORY_DAYS` | `365` | Whole days ≥ 0 | Days a finished query is kept in the copy, counted from when it finished, including queries of deleted workspaces. `0` keeps every query. Audit events follow `AUDIT_RETENTION_DAYS`. |
| `SYSTEM_CATALOG_RETENTION_DAYS` | `365` | Whole days ≥ 0 | Days the copy keeps agent events and minutes, SQL sessions, table health samples and maintenance applies, after DuckHaven's own pages have dropped them and their agent or table is gone. `0` keeps every row. |
| `SYSTEM_CATALOG_METADATA_REFRESH_S` | `900` | A number of seconds > 0 | Seconds between whole reads of each catalog into `info_schema`, which picks up changes made outside DuckHaven. A change made through DuckHaven is read within a publish interval or two regardless. |
| `SYSTEM_CATALOG_READER_CONNECTION_LIMIT` | `20` | An integer ≥ 1 | Connections the reader login may hold at once. |
| `SYSTEM_CATALOG_AGENT_HOST` / `SYSTEM_CATALOG_AGENT_PORT` | `postgres` / `5432` | A host name and a port | How **agents** reach the database when a query reads the [system catalog](../../querying/system-catalog.md). Set the host to an address reachable from the agent host when agents run elsewhere. |
| `SYSTEM_CATALOG_AGENT_DATABASE` | `duckhaven_system` | A database name | The database agents attach, as `dh_system_reader`. |

## Maintenance advisor

Gates and tunes the background [maintenance advisor](../../data/maintenance.md) scanner that runs inside the API
process. The runtime cadence (off/hourly/daily) and profile are set at runtime in **Admin → Maintenance**, not here —
these variables only control the loop itself. Across multiple API replicas the scanner is leader-elected via a Postgres
advisory lock, so only one cycle runs at a time — leave it enabled everywhere (see
[High availability](../../deployment/high-availability.md)).

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `MAINTENANCE_SCANNER_ENABLED` | `true` | `true`, `false` | Whether this replica participates in the (leader-elected) scanner loop. Safe to leave `true` on every replica; set `false` only to exclude a replica entirely. |
| `MAINTENANCE_SCAN_TICK_S` | `900` | A number of seconds | How often (seconds) the loop wakes to check whether a scan is due per the runtime cadence. |
| `MAINTENANCE_DEEP_SCAN_INTERVAL_S` | `604800` (7 days) | A number of seconds | How often the expensive orphan/storage tier runs; cheap metadata probes run every due cycle. |

## Lineage

Tunes how [lineage](../../metadata/lineage.md) ages.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `LINEAGE_STALE_AFTER_DAYS` | `30` | Whole days | How long a relationship goes unconfirmed before the graph marks it stale. Applied to each producer's own claim, so an import that stopped running ages out while a query still confirming the same pair keeps the edge current. Stale relationships are marked, never removed. `0` disables the concept. |

## Catalog storage migration

Gates and tunes the background runner that performs
[catalog storage migrations](../../data/migrate-catalog-storage.md). Like the scheduler it is leader-elected via a
Postgres advisory lock, so only one replica advances a given migration — leave it enabled everywhere.

| Variable | Default | Allowed values | Description |
|---|---|---|---|
| `MIGRATION_RUNNER_ENABLED` | `true` | `true`, `false` | Whether this replica participates in the (leader-elected) migration runner. Safe to leave `true` on every replica; set `false` only to exclude a replica entirely. |
| `MIGRATION_RUNNER_TICK_S` | `30` | A number of seconds | How often (seconds) the runner wakes to claim and advance an in-flight migration. |
| `MIGRATION_RETENTION_DAYS` | `7` | Whole days | How long the old backend's data is retained after a successful cutover before the source Polaris catalog is dropped. The window during which a migration can be reversed. |

## Related

- [DuckLake](../../data/ducklake.md): the catalog kind the DuckLake settings serve.
- [System catalog](../../querying/system-catalog.md): the `duckhaven` catalog these settings publish.
- [Lakehouse maintenance](../../data/maintenance.md): what the maintenance advisor reports.
