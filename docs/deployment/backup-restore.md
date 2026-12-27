---
type: how-to
---

# Backup and restore

Back up DuckHaven's Postgres databases and its secret key, restore them, and upgrade Postgres to a new major version
without losing data.

DuckHaven's durable state is the `postgres_data` volume and the `api_data` volume. Postgres holds four databases. A
working install needs the first three; the fourth is refilled from `duckhaven` when lost, apart from the query history
of deleted workspaces, which only it keeps:

| Database | Holds |
|---|---|
| `duckhaven` | Users, workspaces, saved queries, history and audit log, agent registrations |
| `polaris` | The Iceberg metastore |
| `ducklake` | The only copy of every DuckLake table's schema, snapshots and file list |
| `duckhaven_system` | The [system catalog](system-catalog.md): a read-only copy of DuckHaven's own records and of each catalog's schemas, tables and columns |

`api_data` holds the generated `SECRET_KEY`. Losing it invalidates every session and token, so back it up with the
databases. Table data lives on your [storage backends](../data/storage-backends.md); back those up with their own
tools.

## Before you begin

- **You need:** shell access to the host that runs the compose stack, in its `deploy/` directory.
- **Applies to:** the single-host compose stack. On the [HA stack](high-availability.md), run `pg_dump` and `psql`
  from a Patroni node through `pg-haproxy`, as in [the HA upgrade](#ha-stack) below.

## Back up the databases

From the stack's directory, dump each database. A dump holds every row and every stored credential, so `umask 077`
makes the files readable by you only:

```bash
umask 077
docker compose exec -T postgres pg_dump -U duckhaven duckhaven | gzip > duckhaven-$(date +%F).sql.gz
docker compose exec -T postgres pg_dump -U duckhaven polaris | gzip > polaris-$(date +%F).sql.gz
docker compose exec -T postgres pg_dump -U duckhaven ducklake | gzip > ducklake-$(date +%F).sql.gz
docker compose exec -T postgres pg_dump -U duckhaven duckhaven_system | gzip > duckhaven_system-$(date +%F).sql.gz
```

Copy the files off the host. A backup on the same disk as the data does not survive that disk. Encrypt the copy that
leaves the host; `gpg --symmetric --cipher-algo AES256 duckhaven-$(date +%F).sql.gz` writes an encrypted `.gpg` file
next to it and asks for a passphrase.

## Back up the secret key

`SECRET_KEY` lives in the `api_data` volume, so archive the volume:

```bash
docker run --rm -v deploy_api_data:/data -v "$PWD":/out alpine \
    sh -c "umask 077 && tar czf /out/duckhaven-api-data-$(date +%F).tgz -C /data ."
```

The archive holds the key that decrypts every stored credential. It is written readable by root only; treat its
copies like the database dumps.

Replace `deploy_api_data` with the name `docker volume ls` shows if your compose project is not called `deploy`. There
is no separate secrets volume; naming one creates an empty volume and archives nothing.

## Back up every night

A systemd timer that runs [`scripts/pg-backup.sh`](../reference/operator-scripts.md#pg-backupsh) at 02:30 ships under
`deploy/systemd/`. The script needs a checkout of the repository on the host, at `/opt/duckhaven` for the units as
shipped.

```bash
sudo cp deploy/systemd/duckhaven-backup.{service,timer} /etc/systemd/system/
# Edit WorkingDirectory and DUCKHAVEN_BACKUP_DIR in the .service first.
sudo systemctl enable --now duckhaven-backup.timer
systemctl list-timers duckhaven-backup.timer
```

Point `DUCKHAVEN_BACKUP_DIR` at a second disk or a NAS mount: the shipped unit sets `/mnt/backup-disk/duckhaven`, and
the script falls back to `/var/duckhaven/backups` when it is unset. The script
writes each dump readable by its owner only, root under the shipped unit, and limits the directory to its owner, which
also covers dumps already in it. A NAS mount that does not keep Unix modes, such as CIFS, makes the script print a
warning, and the mount options decide who can read the dumps: mount it owner-only, for example with
`file_mode=0600,dir_mode=0700`.

## Restore

1. Restore object storage first, if you are restoring it too; see
   [Restoring DuckLake catalogs](#restoring-ducklake-catalogs).
2. Restore the secret key into a new volume:

    ```bash
    docker volume create deploy_api_data
    docker run --rm -v deploy_api_data:/data -v "$PWD":/in alpine \
        tar xzf /in/duckhaven-api-data-2026-03-05.tgz -C /data
    ```

3. Start Postgres alone, and load the dumps into the databases of the same names:

    ```bash
    docker compose up -d postgres
    gunzip -c duckhaven-2026-03-05.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven
    gunzip -c polaris-2026-03-05.sql.gz | docker compose exec -T postgres psql -U duckhaven polaris
    gunzip -c ducklake-2026-03-05.sql.gz | docker compose exec -T postgres psql -U duckhaven ducklake
    gunzip -c duckhaven_system-2026-03-05.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven_system
    ```

4. Start the rest of the stack: `docker compose up -d`.

Each DuckLake catalog's login role (`dl_⟨catalog⟩`) is a Postgres role, which `pg_dump` does not include. On a fresh
Postgres, loading the `ducklake` dump prints `ERROR:  role "dl_⟨catalog⟩" does not exist` for each of the catalog's
grants, hundreds of times for a large catalog; the tables and rows still load. Once the API is up, run the
`reconcile-roles` call in [Enable DuckLake](ducklake.md#on-an-existing-install) to recreate every catalog's login.
Running a query does not recreate it: the query fails with
`password authentication failed for user "dl_⟨catalog⟩"`.

The system catalog's reader login, `dh_system_reader`, is left out the same way. On a fresh Postgres, loading the
`duckhaven_system` dump prints `ERROR:  role "dh_system_reader" does not exist` for its grants; that is harmless, as the
API creates the login and its grants when it starts.

### Restoring DuckLake catalogs

An Iceberg table cannot get out of step with its metadata, which sits beside the data in object storage. A DuckLake
catalog's metadata is in the `ducklake` database and its data in object storage, two systems that can be restored to
different moments. **Restore object storage first, then the `ducklake` database from the newest dump no newer than
the storage snapshot.** The two ways to get it wrong differ:

- **Catalog older than storage:** the catalog does not know the newest Parquet files. They cost storage and nothing
  else, and queries return the older, consistent state. Aim for this.
- **Catalog newer than storage:** the catalog names files the restored storage lacks, and queries on those tables fail
  on a missing file. This is the case that looks like corruption.

After restoring, run [`scripts/ducklake-check.py`](../reference/operator-scripts.md#ducklake-checkpy), which reports
both directions for every DuckLake catalog and deletes nothing.

!!! warning "The `ducklake` database is not optional"
    A DuckLake table's schema, snapshots and file list exist only in the `ducklake` database. A backup of object storage
    without it leaves Parquet nothing can read; unlike Iceberg, there is no metadata in the bucket to rebuild from.

## Data on each backend

- **`s3` and `adls_gen2`:** durability is your cloud provider's. Turn on S3 versioning and replication, or ADLS soft
  delete and redundancy, to match your target.
- **`object_store`, the bundled store:** it has no off-host copy, and the storage admin page says so. Back up its
  volume, or mirror the bucket to another store.

## Upgrade Postgres to a new major version

Postgres cannot start on a data directory from another major version, so bumping the image tag in place makes the
container restart in a loop. A major upgrade is a dump and restore.

### Base stack

```bash
# 1. Dump the databases from the running, old-version stack.
docker compose exec -T postgres pg_dump -U duckhaven duckhaven | gzip > duckhaven-preupgrade.sql.gz
docker compose exec -T postgres pg_dump -U duckhaven polaris | gzip > polaris-preupgrade.sql.gz
docker compose exec -T postgres pg_dump -U duckhaven ducklake | gzip > ducklake-preupgrade.sql.gz
docker compose exec -T postgres pg_dump -U duckhaven duckhaven_system | gzip > duckhaven_system-preupgrade.sql.gz

# 2. Stop the stack and remove the old data volume. The new Postgres creates
#    empty `polaris`, `ducklake` and `duckhaven_system` databases on first start.
docker compose down
docker volume rm deploy_postgres_data   # the name `docker volume ls` shows

# 3. Start Postgres on the new image alone.
docker compose up -d postgres

# 4. Restore the databases.
gunzip -c duckhaven-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven
gunzip -c polaris-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven polaris
gunzip -c ducklake-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven ducklake
gunzip -c duckhaven_system-preupgrade.sql.gz | docker compose exec -T postgres psql -U duckhaven duckhaven_system

# 5. Start the rest. Migrations and the Polaris bootstrap find their work done.
docker compose up -d
```

If you have DuckLake catalogs, then recreate their logins with the `reconcile-roles` call in
[Enable DuckLake](ducklake.md#on-an-existing-install).

### HA stack

The same steps, run against the Patroni cluster through `pg-haproxy`, which routes to the current leader. The HA
stack does not create a `ducklake` or `duckhaven_system` database (see
[High availability](high-availability.md#limitations)), so there are two databases to move:

```bash
# 1. Dump both databases from a Patroni node; the HAProxy image has no Postgres client.
docker compose -f deploy/docker-compose.ha.yml exec patroni-1 \
    sh -c 'PGPASSWORD=$DUCKHAVEN_DB_PASSWORD pg_dump -h pg-haproxy -U duckhaven duckhaven' \
    | gzip > duckhaven-preupgrade.sql.gz
docker compose -f deploy/docker-compose.ha.yml exec patroni-1 \
    sh -c 'PGPASSWORD=$DUCKHAVEN_DB_PASSWORD pg_dump -h pg-haproxy -U duckhaven polaris' \
    | gzip > polaris-preupgrade.sql.gz

# 2. Stop the cluster and remove both node volumes.
docker compose -f deploy/docker-compose.ha.yml down
docker volume rm deploy_patroni1_data deploy_patroni2_data

# 3. Start the cluster on the new image; its first start recreates the empty databases.
docker compose -f deploy/docker-compose.ha.yml up -d etcd patroni-1 patroni-2 pg-haproxy

# 4. Confirm a leader was elected.
docker compose -f deploy/docker-compose.ha.yml exec patroni-1 patronictl list

# 5. Restore both databases.
gunzip -c duckhaven-preupgrade.sql.gz | docker compose -f deploy/docker-compose.ha.yml exec -T patroni-1 \
    sh -c 'PGPASSWORD=$DUCKHAVEN_DB_PASSWORD psql -h pg-haproxy -U duckhaven duckhaven'
gunzip -c polaris-preupgrade.sql.gz | docker compose -f deploy/docker-compose.ha.yml exec -T patroni-1 \
    sh -c 'PGPASSWORD=$DUCKHAVEN_DB_PASSWORD psql -h pg-haproxy -U duckhaven polaris'

# 6. Start the rest of the stack.
docker compose -f deploy/docker-compose.ha.yml up -d
```

## Check that it worked

Sign in, open a workspace, and run a query on a table from each catalog kind you use. For DuckLake catalogs, also run
`scripts/ducklake-check.py`, which exits non-zero if a catalog names a file storage does not have.

## If it goes wrong

### Postgres restarts in a loop after an image update

The data directory is from an older major version. Restore the old image tag, then follow
[Upgrade Postgres to a new major version](#upgrade-postgres-to-a-new-major-version).

### Everyone is signed out after a restore, and tokens stop working

The `api_data` volume was not restored, so a new `SECRET_KEY` was generated. Restore the volume from the same backup
and restart the API. Tokens issued under the new key will stop working.

### DuckLake queries fail on a missing file after a restore

The `ducklake` database is newer than the restored storage. Restore an older catalog dump, no newer than the storage
snapshot; see [Restoring DuckLake catalogs](#restoring-ducklake-catalogs).

## Related

- [Operator scripts](../reference/operator-scripts.md): `pg-backup.sh` and `ducklake-check.py`.
- [Enable DuckLake](ducklake.md): the `ducklake` database and its roles.
- [High availability](high-availability.md): the Patroni cluster.
