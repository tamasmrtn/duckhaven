---
type: concept
---

# What is DuckHaven?

DuckHaven is a self-hosted data lakehouse. It runs on your hardware, keeps your data in storage you own, and costs what
that hardware costs.

The open-source pieces already existed. [Apache Iceberg](https://iceberg.apache.org/) is a transactional table format.
[Apache Polaris](https://polaris.apache.org/) is a catalog that governs Iceberg tables and vends short-lived storage
credentials. [DuckDB](https://duckdb.org/) is fast enough that most teams never need a cluster. What was missing was a
layer that knows who your users are, what they may touch, which engine runs their query, and what happened afterwards.
DuckHaven is that layer: one Docker Compose stack that turns the three projects into a system a team can work in.

## The problem it solves

The open components are all available, but wiring them into something you would let colleagues use is a platform
project most teams cannot justify. So they rent a lakehouse from a vendor, who then holds the data and sets the bill.
DuckHaven turns running your own into a Docker Compose deployment.

## What you get

Tables live in [catalogs](../data/catalogs.md) of two kinds: Apache Iceberg, governed by Polaris, or
[DuckLake](../data/ducklake.md), with its metadata in Postgres. Both keep their data on object storage you own: the
bundled object store, S3, or ADLS Gen 2. A catalog can move between backends without losing a snapshot. Compute is
DuckDB [agents](../compute/agents.md) that you choose per query and that can scale to zero between runs. Access is
governed down to the table, with single sign-on, machine identities, and a record of who ran what.

The stack also includes the parts a self-hosted setup usually goes without: column-level
[lineage](../metadata/lineage.md), a [semantic layer](../metadata/semantic-layer.md), a
[maintenance advisor](../data/maintenance.md), and [governed access for AI agents](../ai/mcp-server.md).

Everything runs on your network, and DuckHaven's own services send nothing outside it.

## Who it is for

Teams that want to own their lakehouse: a homelab on one box, or a company that would rather not put its data in
someone else's account. Start with the bundled agent, add hosts when queries outgrow it, and turn on
[elastic compute](../compute/elastic-compute.md) when you would rather not pay for idle agents.

DuckHaven is not a Spark replacement or a notebook platform, and it is not built to face the public internet.
[How DuckHaven works](how-duckhaven-works.md#boundaries) lists its boundaries.

## Related

- [Quickstart](quickstart.md): install DuckHaven and run a first query in about fifteen minutes.
- [How DuckHaven works](how-duckhaven-works.md): the control plane, agents and storage, and what happens when a query
  runs.
- [Workspaces](../access/workspaces.md): how members, roles and catalogs come together for a team.
