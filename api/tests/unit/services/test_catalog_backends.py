"""The catalog-metadata seam: registry, capabilities and error translation.

Polaris behaviour is covered end to end by `routers/test_schemas.py`.
"""

from __future__ import annotations

import pytest
from fake_polaris import FakePolaris

from api.models.catalog import KIND_DUCKLAKE, KIND_ICEBERG_POLARIS, Catalog
from api.services.catalog_backends import (
    CatalogBackend,
    CatalogBackendBadRequest,
    CatalogBackendConflict,
    CatalogBackendNotFound,
    CatalogBackendUnavailable,
    backend_for,
    capabilities_for,
)
from api.services.catalog_backends.polaris import PolarisCatalogBackend, _translate
from api.services.polaris import (
    PolarisBadRequestError,
    PolarisColumn,
    PolarisConflictError,
    PolarisError,
    PolarisNotFoundError,
    PolarisSchema,
    PolarisServerError,
    PolarisTable,
    PolarisView,
)


def _catalog(kind: str = KIND_ICEBERG_POLARIS) -> Catalog:
    return Catalog(slug="raw", name="raw", kind=kind, polaris_name="raw")


def test_iceberg_catalog_resolves_to_the_polaris_backend():
    backend = backend_for(_catalog(), polaris=object())
    assert isinstance(backend, PolarisCatalogBackend)
    assert backend.kind == KIND_ICEBERG_POLARIS


def test_both_backends_implement_every_protocol_method():
    """Catches a method added to the Protocol without an implementation.

    Names only; signatures still need a type checker.
    """
    from api.services.catalog_backends.ducklake import DuckLakeCatalogBackend

    required = {
        name
        for name in dir(CatalogBackend)
        if not name.startswith("_") and callable(getattr(CatalogBackend, name, None))
    }
    for impl in (PolarisCatalogBackend, DuckLakeCatalogBackend):
        missing = required - {n for n in dir(impl) if not n.startswith("_")}
        assert not missing, f"{impl.__name__} is missing {sorted(missing)}"


def test_iceberg_catalog_without_a_client_is_refused():
    with pytest.raises(CatalogBackendUnavailable, match="Polaris client"):
        backend_for(_catalog(), polaris=None)


def test_unknown_kind_is_refused_by_name():
    with pytest.raises(CatalogBackendUnavailable, match="something_new"):
        backend_for(_catalog(kind="something_new"), polaris=object())
    with pytest.raises(CatalogBackendUnavailable):
        capabilities_for("something_new")


@pytest.mark.parametrize(
    ("polaris_exc", "expected"),
    [
        (PolarisNotFoundError("gone"), CatalogBackendNotFound),
        (PolarisBadRequestError("bad"), CatalogBackendBadRequest),
        (PolarisConflictError("dupe"), CatalogBackendConflict),
        (PolarisServerError("boom"), CatalogBackendUnavailable),
        (PolarisError("generic"), CatalogBackendUnavailable),
    ],
)
def test_polaris_errors_translate_one_to_one(polaris_exc, expected):
    """The mapping stays 1:1 with the app-level handler's status codes."""
    translated = _translate(polaris_exc)
    assert isinstance(translated, expected)
    assert str(translated) == str(polaris_exc)


def test_iceberg_capabilities_are_honest():
    caps = capabilities_for(KIND_ICEBERG_POLARIS)
    # Spark/Trino/Flink/PyIceberg can read these tables, unlike DuckLake.
    assert caps.external_engine_readable is True
    assert caps.supports_storage_migration is True
    assert set(caps.supported_storage_kinds) == {"object_store", "s3", "adls_gen2"}


def test_ducklake_catalog_resolves_to_the_ducklake_backend():
    from api.services.catalog_backends.ducklake import DuckLakeCatalogBackend

    backend = backend_for(_catalog(kind=KIND_DUCKLAKE), polaris=None)
    assert isinstance(backend, DuckLakeCatalogBackend)
    assert backend.kind == KIND_DUCKLAKE


def test_ducklake_capabilities_state_the_trade_off():
    caps = capabilities_for(KIND_DUCKLAKE)
    # The one genuine trade-off: no other engine can open these tables.
    assert caps.external_engine_readable is False
    # Everything else it does at least as well. Relocating is a prefix copy
    # plus one row; maintenance it can actually run.
    assert caps.supports_storage_migration is True
    assert caps.supports_maintenance_apply is True


def test_iceberg_keeps_every_capability_it_had():
    """The whole exercise is additive: nothing DuckLake gained was taken from
    the default kind."""
    caps = capabilities_for(KIND_ICEBERG_POLARIS)
    assert caps.external_engine_readable is True
    assert caps.supports_storage_migration is True
    # The exception, and it is the extension's doing rather than a choice.
    assert caps.supports_maintenance_apply is False


class _Polaris:
    """Two schemas, one table each; `gone` is listed but deleted before its load."""

    def __init__(self) -> None:
        self.loaded: list[tuple[str, str]] = []

    async def list_schemas(self, catalog):
        return [PolarisSchema(name=n, catalog_name=catalog) for n in ("analytics", "staging")]

    async def list_tables(self, catalog, schema):
        name = {"analytics": "orders", "staging": "gone"}[schema]
        return [PolarisTable(name=name, catalog_name=catalog, schema_name=schema)]

    async def list_views(self, catalog, schema):
        return {"analytics": ["daily"], "staging": []}[schema]

    async def get_view(self, catalog, schema, name):
        return PolarisView(
            name=name, catalog_name=catalog, schema_name=schema, view_definition="SELECT 1"
        )

    async def get_table(self, catalog, schema, name):
        self.loaded.append((schema, name))
        if name == "gone":
            raise PolarisNotFoundError(name)
        column = PolarisColumn(
            name="id", type_text="long", type_name="LONG", position=0, duckdb_type="BIGINT"
        )
        return PolarisTable(name=name, catalog_name=catalog, schema_name=schema, columns=[column])


async def test_an_iceberg_catalog_is_described_table_by_table():
    """Its listing has no columns, so each table is loaded; one dropped meanwhile is left out."""
    polaris = _Polaris()

    description = await PolarisCatalogBackend(polaris).describe_catalog(_catalog())

    assert [s.name for s in description.schemas] == ["analytics", "staging"]
    assert [(t.schema_name, t.name) for t in description.tables] == [("analytics", "orders")]
    assert [(c.name, c.duckdb_type) for c in description.tables[0].columns] == [("id", "BIGINT")]
    assert sorted(polaris.loaded) == [("analytics", "orders"), ("staging", "gone")]
    assert [(v.schema_name, v.name) for v in description.views] == [("analytics", "daily")]


async def test_deprovisioning_drops_views_and_tables_before_their_namespace():
    fake = FakePolaris()
    await fake.create_catalog("lake", storage_type="S3", base_location="s3://b/lake")
    await fake.create_schema("lake", "analytics")
    await fake.create_table(catalog="lake", schema="analytics", name="t", columns=[])
    fake.views.add(("lake", "analytics", "v"))
    catalog = _catalog()
    catalog.polaris_name = "lake"

    await PolarisCatalogBackend(fake).deprovision(catalog)

    assert not fake.catalogs and not fake.schemas and not fake.tables and not fake.views
