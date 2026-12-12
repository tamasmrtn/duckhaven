---
type: how-to
---

# Enable DuckLake

[DuckLake](../data/ducklake.md) is a second [catalog](../data/catalogs.md) kind, available by default. It adds
nothing to the stack: it uses the PostgreSQL and object storage DuckHaven already runs.

Read [the trade-off](../data/ducklake.md#the-trade-off-stated-plainly) before choosing it. A DuckLake table is read
by DuckDB and nothing else, though the catalog can be
[exported to Iceberg](../data/ducklake.md#exporting-to-iceberg) later.

Everything on this page is about the PostgreSQL side, which a new install sets up for itself. An install that predates
DuckLake needs one command — see [On an existing install](#on-an-existing-install).

## Before you begin

- **You need:** shell access to the control-plane host. On an install that predates DuckLake, also a checkout of the
  repository: `scripts/enable-ducklake.sh` runs against the checkout's `deploy/docker-compose.yml`, which the
  [install](install.md)'s download does not include.
- **For the REST call,** `DH` set to your DuckHaven's address and `DH_TOKEN` to an admin's
  [personal access token](../access/service-accounts.md).

DuckLake has these requirements:

| Requirement | Why |
|---|---|
| A `ducklake` database | Holds one schema per catalog, containing that catalog's `ducklake_*` tables |
| A login role per catalog | Created by the API as `dl_<catalog>`, granted only on that catalog's own schema |
| `postgres` on the agent network | Agents connect to the catalog database directly — there is no vendor in front of it |
| An agent image with `ducklake` + `postgres` | Baked in; an agent on an isolated network cannot download them at runtime |

## On a new install

Nothing to do. `deploy/postgres-init/20-create-ducklake-db.sh` creates the database and locks down its default grants
on first boot, and `DUCKLAKE_ENABLED` defaults to `true`. There is no password to choose: each catalog's login is
created with a generated one when the catalog is provisioned.

Set `DUCKLAKE_ENABLED=false` in `deploy/.env` to remove the option from the create dialog entirely.

## On an existing install

`/docker-entrypoint-initdb.d` only runs against an empty data directory, so an installation that predates DuckLake
never sees the init script. Run the same work against the running stack:

```bash
scripts/enable-ducklake.sh
```

It is idempotent. Then restart the API and Postgres so the new network membership takes effect:

```bash
docker compose up -d postgres api
```

If the deployment already has DuckLake catalogs — from a version before per-catalog roles — create their logins in one
step rather than waiting for each to be browsed:

```bash
curl -s -X POST "$DH/api/admin/catalogs/ducklake/reconcile-roles" \
  -H "Authorization: Bearer $DH_TOKEN"
```

It answers with how many catalogs it found and how many logins it brought in line:

```json
{"catalogs": 3, "reconciled": 3}
```

Agents need an image containing the `ducklake` and `postgres` extensions. An older agent keeps working for other
catalogs; it is not offered for a DuckLake catalog, and the error says which extension it lacks.

## Why the isolation matters

This is the part worth understanding rather than copying.

An Iceberg catalog's agent never holds a credential: Polaris vends short-lived storage credentials when the agent
attaches. DuckLake has no such vendor — the agent *is* the catalog client, so it needs a PostgreSQL login, and
`postgres` has to join the otherwise-isolated `duckhaven_internal` network for it to connect.

Two things keep that acceptable.

**Each catalog has its own login.** A catalog `raw` gets a role `dl_raw`, granted `USAGE` and DML on `cat_raw` and
nothing else. An agent serving `raw` therefore holds no credential that reaches `curated`'s metadata. That isolation is
enforced by PostgreSQL rather than by DuckHaven's SQL parser — which matters, because the alternative is trusting a
denylist to catch every way a statement might name another catalog's schema.

**The default grants are revoked.** PostgreSQL grants `CONNECT` on every database to `PUBLIC`, and `CREATE` on the
`public` schema too before version 15. Without the revokes in the setup script, every per-catalog role would inherit the
right to open `duckhaven` — the database holding users, password hashes and session tokens — and the scheme above would
be decorative.

!!! warning "Do not widen a catalog role"
    Granting a `dl_*` role access to the `duckhaven` database, to another catalog's schema, or configuring agents with
    the owner credential, undoes all of this. The API connects as the owner; agents must not.

The passwords are stored in DuckHaven's `credentials` table, unencrypted — the same as session tokens and the Polaris
client secret. What makes that acceptable is precisely the revoke above: a DuckLake role cannot open the `duckhaven`
database at all, so a compromised agent cannot read the table its own password lives in.

### Rotating a catalog's login

```bash
curl -X POST -H "Authorization: Bearer $PAT" \
    http://localhost:8000/api/catalogs/<catalog-id>/ducklake/rotate-role
```

New dispatches use the new password immediately. An open SQL session keeps working — PostgreSQL does not
re-authenticate an established connection — so the response reports how many sessions are still holding the old one.
They pick it up when they close.

Storage credentials are minted by the API per query and never written to agent disk. For external S3 they are STS
credentials expiring within the hour; for ADLS Gen 2, a user-delegation SAS that grants the catalog's whole container.
For the bundled object store they are the store's static key — weaker than what Polaris vends, and worth knowing if
that matters to you. Whatever the backend, the agent scopes each credential to its catalog's own prefix, so a query
that attaches several catalogs reads each catalog's data only with that catalog's credential.

!!! warning "ADLS Gen 2 is implemented but unexercised"
    The bundled object store and external S3 are verified end to end — external S3 against a real STS `AssumeRole`,
    including writing Parquet and purging it on drop. **ADLS Gen 2 has never been run against a real storage
    account**, because there is no local substitute: Azurite has no Entra, so no user-delegation SAS.
    This did not change when DuckLake became available by default — treat a DuckLake catalog on ADLS as untested until
    you have tried it on a non-production account of your own.

## Back up the catalog database

A DuckLake table's schema, snapshots and file list live **only** in the `ducklake` database. A backup without it leaves
Parquet in object storage that nothing can read.

`scripts/pg-backup.sh` picks the database up automatically once it exists. If you back up by other means, add it.

## A DuckLake-only deployment

If every catalog is DuckLake, Polaris is not needed at all. Bring the stack up with the override that removes it:

```bash
docker compose -f docker-compose.yml -f docker-compose.ducklake-only.yml up -d
```

That drops `polaris` and `polaris-bootstrap`, leaving eight services instead of ten.

Registering an external S3 or ADLS Gen 2 backend still works there. The health check that runs when you save one
normally proves reachability by provisioning a throwaway Polaris catalog; with no Polaris to ask, it mints the same
short-lived credentials a DuckLake attach uses and lists the storage directly. That exercises the `AssumeRole` or
user-delegation-SAS path you actually care about.

!!! warning "One-way for existing catalogs"
    Do this only on a deployment with no Iceberg catalogs. Removing Polaris makes any existing Iceberg catalog
    unreadable until it is brought back.

## Turning it off

Set `DUCKLAKE_ENABLED=false` and restart the API. Existing DuckLake catalogs stop being reachable but are not deleted;
their metadata schemas and Parquet stay where they are, and re-enabling the flag restores access. Drop the catalogs
first if you want the data gone — dropping a catalog purges its object-storage prefix.

## If it goes wrong

- **The catalog dialog offers no DuckLake kind.** `DUCKLAKE_ENABLED` is `false`, or the deployment is the
  [HA stack](high-availability.md#limitations), which does not set DuckLake up.
- **Creating a DuckLake catalog fails on an existing install.** The `ducklake` database does not exist; run
  `scripts/enable-ducklake.sh` as in [On an existing install](#on-an-existing-install).
- **"No compatible agent is connected".** No agent has the `ducklake` and `postgres` extensions; update the agent
  image.
- **Queries fail with `password authentication failed for user "dl_⟨catalog⟩"`.** The catalog's login exists but
  its password differs from the one DuckHaven stored. Using a catalog recreates a missing login but leaves an
  existing login's password as it is. Run the `reconcile-roles` call in
  [On an existing install](#on-an-existing-install), which applies every catalog's stored password, or
  [rotate the catalog's login](#rotating-a-catalogs-login).

## Related

- [DuckLake](../data/ducklake.md) — what it is and what it trades away.
- [Create a DuckLake catalog](../data/create-a-ducklake-catalog.md) — the walkthrough.
- [Configure storage](../data/configure-storage.md) — the orthogonal axis.
