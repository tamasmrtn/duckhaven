import { useQueries, useQuery } from "@tanstack/react-query";
import { schemasApi } from "@/api/schemas";
import { isView } from "@/features/catalog/relation";

// Schemas/tables are scoped to a catalog. The catalog slug is part of every
// query key so a workspace's catalogs never share cache entries, and it is
// required: without one there is nothing to list, so the query stays disabled.

export function useSchemas(ws: string, catalog: string) {
  return useQuery({
    queryKey: ["workspace", ws, "catalog", catalog, "schemas"],
    queryFn: () => schemasApi.listSchemas(ws, catalog),
    enabled: !!ws && !!catalog,
  });
}

function tablesQuery(ws: string, catalog: string, schema: string) {
  return {
    queryKey: ["workspace", ws, "catalog", catalog, "schema", schema, "tables"],
    queryFn: () => schemasApi.listTables(ws, catalog, schema),
    enabled: !!ws && !!catalog && !!schema,
  };
}

export function useTables(ws: string, catalog: string, schema: string) {
  return useQuery(tablesQuery(ws, catalog, schema));
}

/** `catalog.schema.name`, lowercased, of every view in the schemas asked for. */
export function useViewNames(
  ws: string,
  schemas: { catalog: string; schema: string }[],
) {
  return useQueries({
    queries: schemas.map((s) => tablesQuery(ws, s.catalog, s.schema)),
    combine: (results) =>
      new Set(
        results.flatMap((result, i) =>
          (result.data ?? [])
            .filter(isView)
            .map((v) =>
              `${schemas[i].catalog}.${schemas[i].schema}.${v.name}`.toLowerCase(),
            ),
        ),
      ),
  });
}

export function useTable(
  ws: string,
  catalog: string,
  schema: string,
  table: string,
) {
  return useQuery({
    queryKey: [
      "workspace",
      ws,
      "catalog",
      catalog,
      "schema",
      schema,
      "table",
      table,
    ],
    queryFn: () => schemasApi.getTable(ws, catalog, schema, table),
    enabled: !!ws && !!catalog && !!schema && !!table,
  });
}

export function useTableSample(
  ws: string,
  catalog: string,
  schema: string,
  table: string,
) {
  return useQuery({
    queryKey: [
      "workspace",
      ws,
      "catalog",
      catalog,
      "schema",
      schema,
      "table",
      table,
      "sample",
    ],
    queryFn: () => schemasApi.sampleRows(ws, catalog, schema, table),
    enabled: !!ws && !!catalog && !!schema && !!table,
    // A denied sample (scoped metadata tier) or missing agent is not worth
    // retrying — surface it to the user immediately.
    retry: false,
  });
}

export function useTableSnapshots(
  ws: string,
  catalog: string,
  schema: string,
  table: string,
) {
  return useQuery({
    queryKey: [
      "workspace",
      ws,
      "catalog",
      catalog,
      "schema",
      schema,
      "table",
      table,
      "snapshots",
    ],
    queryFn: () => schemasApi.tableSnapshots(ws, catalog, schema, table),
    enabled: !!ws && !!catalog && !!schema && !!table,
  });
}
