"""Engine state-machine tests with a fake Polaris and a stubbed relocate.

Storage IO (relocate) is stubbed so these exercise orchestration: phase
transitions, the atomic cutover (catalog re-point), failure leaving the catalog
untouched, cancellation, and crash-resume skipping already-registered tables.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from api.models.catalog import Catalog
from api.models.catalog_migration import CatalogMigration, CatalogMigrationTable
from api.models.storage_backend import StorageBackend
from api.models.user import User
from api.services.migration import ducklake, engine, relocate
from api.services.migration.relocate import RelocateResult


@pytest.fixture(autouse=True)
def _stub_relocate(monkeypatch):
    """Replace the real copy with a no-op that just rewrites the metadata URI."""

    def fake_relocate(*, source_metadata_location, old_prefix, new_prefix, **_):
        return RelocateResult(
            target_metadata_location=source_metadata_location.replace(old_prefix, new_prefix),
            bytes_copied=10,
        )

    monkeypatch.setattr(relocate, "relocate_table", fake_relocate)


async def _seed(db, fake, *, source_kind="object_store"):
    user = User(email=f"{uuid.uuid4().hex}@t.local", password_hash="x", name="A", role="user")
    db.add(user)
    await db.flush()
    source = StorageBackend(kind=source_kind, name="src", root_uri="/tmp/src", created_by=user.id)
    target = StorageBackend(
        kind="object_store", name="dst", root_uri="/tmp/dst", created_by=user.id
    )
    db.add_all([source, target])
    await db.flush()
    catalog = Catalog(
        slug="srccat",
        name="Src",
        polaris_name="srccat",
        storage_backend_id=source.id,
        created_by=user.id,
    )
    db.add(catalog)
    await db.flush()
    # Source side in Polaris: one schema, one table.
    await fake.create_catalog("srccat", storage_type="S3", base_location="s3://b/srccat")
    await fake.create_schema("srccat", "analytics")
    await fake.create_table(catalog="srccat", schema="analytics", name="t", columns=[])
    return user, source, target, catalog


async def test_happy_path_cuts_over(db_session, fake_polaris):
    user, source, target, catalog = await _seed(db_session, fake_polaris)
    mig = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        created_by=user.id,
    )
    db_session.add(mig)
    await db_session.commit()

    await engine.process_migration(db_session, fake_polaris, mig)
    await db_session.refresh(mig)
    await db_session.refresh(catalog)

    assert mig.status == "completed"
    assert mig.tables_total == 1 and mig.tables_done == 1
    # Atomic cutover: catalog now points at the shadow + target backend.
    assert catalog.polaris_name == mig.shadow_polaris_name
    assert catalog.storage_backend_id == target.id
    assert mig.source_polaris_name == "srccat"
    # A per-table placeholder was created in the shadow catalog to get Polaris to
    # assign it a location and vend destination credentials scoped to it (not a
    # single shared probe reused across every table — that credential wouldn't
    # extend to other tables on backends whose vending is directory-scoped, e.g.
    # ADLS Gen2).
    assert any(
        b["catalog"] == mig.shadow_polaris_name and b["schema"] == "analytics" and b["name"] == "t"
        for b in fake_polaris.created_table_bodies
    )
    # The shadow table is registered with the real rewritten metadata, not left
    # holding the discarded placeholder's own metadata (which would happen if
    # register_table silently no-op'd on a conflict because the placeholder was
    # never dropped first).
    mt = (
        await db_session.execute(
            sa.select(CatalogMigrationTable).where(
                CatalogMigrationTable.migration_id == mig.id,
                CatalogMigrationTable.schema_name == "analytics",
                CatalogMigrationTable.table_name == "t",
            )
        )
    ).scalar_one()
    registered = fake_polaris.tables[(mig.shadow_polaris_name, "analytics", "t")]
    assert registered.storage_location == mt.target_metadata_location
    assert "file:///w/" not in registered.storage_location


async def test_a_catalog_with_views_is_not_migrated(db_session, fake_polaris):
    user, source, target, catalog = await _seed(db_session, fake_polaris)
    fake_polaris.views.update({("srccat", "analytics", "v2"), ("srccat", "analytics", "v1")})
    mig = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        created_by=user.id,
    )
    db_session.add(mig)
    await db_session.commit()

    await engine.process_migration(db_session, fake_polaris, mig)
    await db_session.refresh(mig)
    await db_session.refresh(catalog)

    assert mig.status == "failed"
    assert mig.error.endswith("analytics.v1, analytics.v2.")
    assert catalog.polaris_name == "srccat"
    assert set(fake_polaris.catalogs) == {"srccat"}  # no shadow was made


async def test_failure_leaves_catalog_on_old_backend(db_session, fake_polaris, monkeypatch):
    user, source, target, catalog = await _seed(db_session, fake_polaris)
    mig = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        created_by=user.id,
    )
    db_session.add(mig)
    await db_session.commit()

    def boom(**_):
        raise RuntimeError("storage unreachable")

    monkeypatch.setattr(relocate, "relocate_table", boom)
    await engine.process_migration(db_session, fake_polaris, mig)
    # The failure path rolls back, which expires every object in the session
    # (not just `mig`) — refresh `source` too before reading its attributes.
    await db_session.refresh(mig)
    await db_session.refresh(catalog)
    await db_session.refresh(source)

    assert mig.status == "failed"
    assert "storage unreachable" in (mig.error or "")
    assert catalog.polaris_name == "srccat"
    assert catalog.storage_backend_id == source.id


async def test_cancel_before_copy(db_session, fake_polaris):
    user, source, target, catalog = await _seed(db_session, fake_polaris)
    mig = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        created_by=user.id,
        cancel_requested=True,
    )
    db_session.add(mig)
    await db_session.commit()

    await engine.process_migration(db_session, fake_polaris, mig)
    await db_session.refresh(mig)
    await db_session.refresh(catalog)

    assert mig.status == "cancelled"
    assert catalog.polaris_name == "srccat"
    assert catalog.storage_backend_id == source.id


async def test_resume_skips_registered_tables(db_session, fake_polaris):
    user, source, target, catalog = await _seed(db_session, fake_polaris)
    shadow = "srccat__mdeadbeef"
    # A second source table so the resume has one already done + one to do.
    await fake_polaris.create_table(catalog="srccat", schema="analytics", name="t2", columns=[])
    # Pretend provisioning already happened: shadow catalog, probe, and t already
    # registered into the shadow on a prior (crashed) run.
    await fake_polaris.create_catalog(shadow, storage_type="S3", base_location="s3://b/sh")
    await fake_polaris.create_schema(shadow, "analytics")
    await fake_polaris.create_schema(shadow, "dh_migration")
    await fake_polaris.create_table(catalog=shadow, schema="dh_migration", name="probe", columns=[])
    await fake_polaris.register_table(shadow, "analytics", "t", "s3://b/sh/t/v1.metadata.json")

    mig = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        created_by=user.id,
        status="copying",
        shadow_polaris_name=shadow,
        source_polaris_name="srccat",
        tables_total=2,
        tables_done=1,
    )
    db_session.add(mig)
    await db_session.flush()
    db_session.add_all(
        [
            CatalogMigrationTable(
                migration_id=mig.id, schema_name="analytics", table_name="t", status="registered"
            ),
            CatalogMigrationTable(
                migration_id=mig.id, schema_name="analytics", table_name="t2", status="pending"
            ),
        ]
    )
    await db_session.commit()

    await engine.process_migration(db_session, fake_polaris, mig)
    await db_session.refresh(mig)
    await db_session.refresh(catalog)

    assert mig.status == "completed"
    assert mig.tables_done == 2
    assert catalog.polaris_name == shadow
    # Both shadow tables present; 't' was not re-registered (would have conflicted).
    assert (shadow, "analytics", "t2") in fake_polaris.tables


NOW = datetime(2026, 1, 31, tzinfo=UTC)


@pytest.fixture
def deleted(monkeypatch):
    """The prefixes the sweep deletes."""
    paths: list[str] = []
    monkeypatch.setattr(ducklake, "_context", lambda backend, path: None)
    monkeypatch.setattr(
        "api.services.migration.storage_io.delete_prefix", lambda ctx, path: paths.append(path)
    )
    return paths


async def _lake(db, *roots):
    """A DuckLake catalog living on the last of ``roots``, one backend for each."""
    user = User(email=f"{uuid.uuid4().hex}@t.local", password_hash="x", name="A", role="user")
    db.add(user)
    await db.flush()
    backends = [
        StorageBackend(kind="s3", name=f"b{i}", root_uri=root, created_by=user.id)
        for i, root in enumerate(roots)
    ]
    db.add_all(backends)
    await db.flush()
    catalog = Catalog(
        slug="lake",
        name="Lake",
        kind="ducklake",
        metadata_schema="cat_lake",
        storage_backend_id=backends[-1].id,
        created_by=user.id,
    )
    db.add(catalog)
    await db.flush()
    return catalog, backends


async def _moved(db, catalog, source, target, *, days_ago, status="completed"):
    migration = CatalogMigration(
        catalog_id=catalog.id,
        source_storage_backend_id=source.id,
        target_storage_backend_id=target.id,
        source_data_path=ducklake.data_path_for(source, catalog.slug),
        target_data_path=ducklake.data_path_for(target, catalog.slug),
        status=status,
        cutover_at=NOW - timedelta(days=days_ago) if status == "completed" else None,
        created_by=catalog.created_by,
    )
    db.add(migration)
    await db.commit()
    return migration


async def _sweep(db, fake, *, older_than_days=7):
    await engine.cleanup_retained(db, fake, older_than=NOW - timedelta(days=older_than_days))


async def test_retention_deletes_the_storage_a_catalog_left(db_session, fake_polaris, deleted):
    catalog, (a, b) = await _lake(db_session, "s3://a/x", "s3://b/x")
    migration = await _moved(db_session, catalog, a, b, days_ago=10)

    await _sweep(db_session, fake_polaris)

    assert deleted == [ducklake.data_path_for(a, "lake")]
    assert migration.source_data_path is None


async def test_retention_keeps_storage_the_catalog_moved_back_to(db_session, fake_polaris, deleted):
    catalog, (b, a) = await _lake(db_session, "s3://b/x", "s3://a/x")
    out = await _moved(db_session, catalog, a, b, days_ago=10)
    back = await _moved(db_session, catalog, b, a, days_ago=9)

    await _sweep(db_session, fake_polaris)

    assert deleted == [ducklake.data_path_for(b, "lake")]
    assert out.source_data_path is None
    assert back.source_data_path is None


async def test_retained_storage_left_twice_waits_for_the_later_window(
    db_session, fake_polaris, deleted
):
    catalog, (a, b) = await _lake(db_session, "s3://a/x", "s3://b/x")
    await _moved(db_session, catalog, a, b, days_ago=10)
    await _moved(db_session, catalog, b, a, days_ago=9)
    await _moved(db_session, catalog, a, b, days_ago=1)

    await _sweep(db_session, fake_polaris)
    assert deleted == []

    await _sweep(db_session, fake_polaris, older_than_days=0)
    assert deleted == [ducklake.data_path_for(a, "lake")]


async def test_retention_keeps_storage_a_running_migration_is_filling(
    db_session, fake_polaris, deleted
):
    catalog, (a, b) = await _lake(db_session, "s3://a/x", "s3://b/x")
    await _moved(db_session, catalog, a, b, days_ago=10)
    await _moved(db_session, catalog, b, a, days_ago=0, status="copying")

    await _sweep(db_session, fake_polaris)

    assert deleted == []


async def test_retention_never_drops_the_live_polaris_catalog(db_session, fake_polaris):
    _, source, target, catalog = await _seed(db_session, fake_polaris)
    db_session.add(
        CatalogMigration(
            catalog_id=catalog.id,
            source_storage_backend_id=source.id,
            target_storage_backend_id=target.id,
            source_polaris_name="srccat",
            status="completed",
            cutover_at=NOW - timedelta(days=10),
            created_by=catalog.created_by,
        )
    )
    await db_session.commit()

    await _sweep(db_session, fake_polaris)

    assert await fake_polaris.list_tables("srccat", "analytics")


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("s3://a/lake/", "s3://a/lake", True),
        ("s3://a/", "s3://a/lake/", True),
        ("s3://a/lake/", "s3://a/", True),
        ("s3://a/lake/", "s3://a/lake2/", False),
        ("s3://a/lake/", "s3://b/lake/", False),
    ],
)
def test_paths_overlap_when_one_holds_the_other(a, b, expected):
    assert ducklake.overlaps(a, b) is expected
