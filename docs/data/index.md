---
type: overview
---

# Data & storage

Create catalogs, choose where their files live, keep their tables healthy, and read any table as it was at an earlier
snapshot.

**Start here:** [Catalogs](catalogs.md) · [Manage catalogs](manage-catalogs.md) · [Configure
storage](configure-storage.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Catalogs](catalogs.md) | A catalog is a collection of schemas and tables with its own metadata store and storage, which any number of workspaces can attach. |
| [Manage catalogs](manage-catalogs.md) | Browse a workspace's catalogs, create, attach, detach and drop catalogs, and create and drop their schemas and tables. |
| [Tables & Iceberg](tables.md) | A table in an Iceberg catalog is an Apache Iceberg table that Polaris manages, with snapshots, schema evolution and time travel. |
| [Snapshots & time travel](snapshots-time-travel.md) | Query a table as it was at an earlier time or snapshot with AT (TIMESTAMP =&gt; …) or AT (VERSION =&gt; …), and browse its snapshot history. |
| [DuckLake](ducklake.md) | A DuckLake catalog keeps its metadata in PostgreSQL and its data as Parquet in object storage; only DuckDB can read it, but DuckHaven can maintain it. |
| [Create a DuckLake catalog](create-a-ducklake-catalog.md) | Create a DuckLake catalog, create and query its tables, and drop it when you are done with it. |
| [Storage backends](storage-backends.md) | A storage backend is an object-storage location, such as a bucket and prefix, where the tables of one or more catalogs live. |
| [Configure storage](configure-storage.md) | Register an AWS S3 or Azure ADLS Gen2 bucket as a storage backend, test it, and create catalogs on it. |
| [Migrate a catalog's storage](migrate-catalog-storage.md) | Move a catalog to another storage backend, such as from the bundled object store to an S3 bucket, with all its data and snapshot history. |
| [Lakehouse maintenance](maintenance.md) | The maintenance advisor scans every table, scores its health, and recommends compaction, snapshot expiry and cleanup; for DuckLake tables it can also run them. |
<!-- vale on -->
<!-- section-index:end -->
