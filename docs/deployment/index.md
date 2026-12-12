---
type: overview
---

# Deploy

Install DuckHaven with Docker Compose, put it behind TLS, make it highly available, update it, and back it up.

**Start here:** [Docker Compose](install.md) · [Reverse proxy & TLS](reverse-proxy-tls.md) · [Updating](updating.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Docker Compose](install.md) | Install DuckHaven on one Linux host with Docker Compose, create the first admin, and keep the install private. |
| [Reverse proxy & TLS](reverse-proxy-tls.md) | Put DuckHaven behind a reverse proxy that terminates TLS, for any deployment reachable beyond a private network. |
| [Enable DuckLake](ducklake.md) | DuckLake is a second catalog kind, available by default. |
| [Enable the system catalog](system-catalog.md) | DuckHaven keeps a read-only copy of its own records and each catalog's metadata in a second Postgres database, duckhaven_system, refreshed every 10 seconds to 5 minutes. |
| [High availability](high-availability.md) | The highly-available topology runs Postgres as a Patroni cluster and several API replicas, so the control plane survives losing a database node or an API container. |
| [Azure with Terraform](azure-terraform.md) | The Terraform in deploy/terraform/ deploys DuckHaven to Azure as managed services, with elastic agents on Container Instances. |
| [Updating](updating.md) | Pull new images and restart the stack; database migrations run on their own when the API starts. |
| [Backup & restore](backup-restore.md) | Back up DuckHaven's Postgres databases and its secret key, restore them, and upgrade Postgres to a new major version without losing data. |
<!-- vale on -->
<!-- section-index:end -->
