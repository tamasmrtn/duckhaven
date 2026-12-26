import { useEffect, useState } from "react";
import { useParams, useNavigate, useSearch } from "@tanstack/react-router";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { ChevronLeft, Pencil, ExternalLink, Trash2, Clock } from "lucide-react";
import { toast } from "sonner";
import { Breadcrumb } from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError } from "@/api/client";
import {
  isComputeRequired,
  requestCompute,
} from "@/features/compute/computeRequest";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { cn } from "@/utils";
import { useTable, useTableSample } from "@/queries/schemas";
import { useDeleteTable, useDeleteView } from "@/queries/schemas.mutations";
import { ResultsTable } from "@/features/worksheet/ResultsTable";
import { StorageIcon } from "@/components/app/StorageIcon";
import { useWorkspace } from "@/queries/workspaces";
import { useSystemCatalog } from "@/queries/systemCatalog";
import { CatalogTree } from "@/features/catalog/CatalogTree";
import { CatalogDetail } from "@/features/catalog/CatalogDetail";
import { SchemaDetail } from "@/features/catalog/SchemaDetail";
import {
  SystemCatalogDetail,
  SystemSchemaDetail,
  SystemTableDetail,
} from "@/features/catalog/SystemCatalogDetail";
import { ConfirmDropDialog } from "@/features/catalog/ConfirmDropDialog";
import { SnapshotHistoryPanel } from "@/features/catalog/SnapshotHistoryPanel";
import { detailTabsListClass } from "@/features/catalog/detailTabs";
import { PermissionsPanel } from "@/features/catalog/PermissionsPanel";
import { TableHealthPanel } from "@/features/health/TableHealthPanel";
import { LineagePanel } from "@/features/lineage/LineagePanel";
import { SemanticPanel } from "@/features/semantic/SemanticPanel";
import { BrokenByDropWarning } from "@/features/semantic/BrokenByDropWarning";
import { alterTemplate, selectTemplate } from "@/features/catalog/worksheetSql";
import { tableFormatDisplay } from "@/features/catalog/catalogKind";
import { isView } from "@/features/catalog/relation";
import { ViewIcon } from "@/features/catalog/ViewIcon";
import {
  formatTableSize,
  INLINED_HINT,
  isInlined,
} from "@/features/catalog/tableSize";
import { useOpenInWorksheet } from "@/features/worksheet/openInWorksheet";
import {
  recordRecentlyViewed,
  getRecentlyViewed,
  isRoutableEntry,
} from "@/utils/recentlyViewed";
import { objectPath } from "@/utils/objectPath";
import type { CatalogTable } from "@/types/catalog";
import { SectionLabel } from "@/components/ui/section-label";

function formatNumber(n: number | null) {
  if (n == null) return "—";
  return n.toLocaleString();
}

// Table-detail tab ids, so an unrecognized ?tab= falls back to Sample instead
// of leaving Radix's controlled Tabs with no matching trigger.
const TABLE_DETAIL_TABS = [
  "sample",
  "history",
  "health",
  "lineage",
  "semantics",
  "permissions",
] as const;

// A view has no snapshots, health or semantic bindings of its own, and has SQL.
const VIEW_DETAIL_TABS = [
  "sample",
  "definition",
  "lineage",
  "permissions",
] as const;

/** Catalog-native facts for the table-detail header. Renders nothing when no
 * metadata has been captured yet. `format_version` is Iceberg-only; the API
 * sends null for DuckLake, so the format is named from `table.format`. */
function TableMetaLine({ table }: { table: CatalogTable }) {
  const parts: string[] = [];
  if (table.format_version != null) {
    parts.push(`Iceberg v${table.format_version}`);
  } else if (table.format) {
    parts.push(tableFormatDisplay(table.format));
  }
  if (table.snapshot_id) parts.push(`snapshot ${table.snapshot_id}`);
  if (table.data_file_count != null)
    parts.push(`${formatNumber(table.data_file_count)} files`);
  if (table.snapshot_at)
    parts.push(`updated ${new Date(table.snapshot_at).toLocaleString()}`);
  if (parts.length === 0 && !table.has_deletes) return null;
  return (
    <p className="flex items-center gap-1.5 text-xs text-text-tertiary">
      {parts.length > 0 && <span>{parts.join(" · ")}</span>}
      {table.has_deletes && (
        <span className="rounded border border-[var(--border-subtle)] px-1.5 py-0.5 font-medium text-text-secondary">
          has deletes
        </span>
      )}
    </p>
  );
}

function TableDetail({
  ws,
  catalog,
  schema,
  table,
  tab,
}: {
  ws: string;
  catalog: string;
  schema: string;
  table: string;
  tab?: string;
}) {
  const { data: tableData, isLoading } = useTable(ws, catalog, schema, table);
  const {
    data: sampleData,
    isLoading: sampleLoading,
    error: sampleError,
  } = useTableSample(ws, catalog, schema, table);
  // In a scoped catalog a `metadata`-tier grant lets you describe a table but
  // not read its rows: the sample endpoint 404s (leaf denials 404 so they don't
  // confirm existence). Since the table detail already loaded, that 404/403 here
  // means "no read access", not "missing" — say so instead of an empty grid.
  const sampleDenied =
    sampleError instanceof ApiError &&
    (sampleError.status === 404 || sampleError.status === 403);
  // Anything else (503 "no compatible agent is connected", a failed read) is
  // the server explaining itself; show that instead of an empty grid.
  const sampleErrorMessage =
    sampleError && !sampleDenied ? sampleError.message : null;
  const sampleNeedsCompute = isComputeRequired(sampleError);
  const { data: workspace } = useWorkspace(ws);
  const navigate = useNavigate();
  const deleteTable = useDeleteTable(ws, catalog, schema);
  const deleteView = useDeleteView(ws, catalog, schema);
  const [dropOpen, setDropOpen] = useState(false);

  useEffect(() => {
    recordRecentlyViewed(ws, { type: "table", catalog, schema, name: table });
  }, [ws, catalog, schema, table]);

  const openWorksheet = useOpenInWorksheet(ws);
  function openInWorksheet(sql: string) {
    void openWorksheet({ sql, title: table });
  }

  if (isLoading) {
    return (
      <div className="flex h-full flex-col gap-4 p-6">
        <Skeleton className="h-8 w-64 animate-shimmer rounded" />
        <Skeleton className="h-24 w-full animate-shimmer rounded" />
      </div>
    );
  }

  if (!tableData)
    return <div className="p-6 text-text-tertiary">Table not found.</div>;

  const view = isView(tableData);
  const tabs: readonly string[] = view ? VIEW_DETAIL_TABS : TABLE_DETAIL_TABS;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Header */}
      <div className="border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2 shrink-0">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              {view ? (
                <ViewIcon
                  className="size-4 text-text-secondary"
                  aria-label="View"
                />
              ) : (
                workspace && (
                  <StorageIcon
                    kind={workspace.storage_backend_kind}
                    className="text-text-secondary"
                  />
                )
              )}
              {view ? (
                <span className="text-xs text-text-secondary">
                  View · {tableFormatDisplay(tableData.format)}
                </span>
              ) : (
                <span className="text-xs text-text-secondary">
                  {tableFormatDisplay(tableData.format)}
                  {/* Iceberg-only: omitted, not shown as OFF, for DuckLake. */}
                  {tableData.format_version != null && (
                    <>
                      {" · Catalog Commits "}
                      {tableData.catalog_commits ? "ON" : "OFF"}
                    </>
                  )}{" "}
                  · {formatNumber(tableData.row_count)} rows ·{" "}
                  <span title={isInlined(tableData) ? INLINED_HINT : undefined}>
                    {formatTableSize(tableData)}
                  </span>
                </span>
              )}
            </div>
            {view && (tableData.owner || tableData.created_at) && (
              <p className="text-xs text-text-tertiary">
                {[
                  tableData.owner && `Owner: ${tableData.owner}`,
                  tableData.created_at &&
                    `Created: ${new Date(tableData.created_at).toLocaleString()}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}
            {tableData.comment && (
              <p className="max-w-prose whitespace-pre-wrap break-words text-xs text-text-secondary">
                {tableData.comment}
              </p>
            )}
            {tableData.last_write_at && (
              <p className="text-xs text-text-tertiary">
                Owner:{" "}
                <span className="text-text-secondary">{tableData.owner}</span> ·
                Last write: {new Date(tableData.last_write_at).toLocaleString()}{" "}
                by {tableData.last_write_by} ({tableData.last_write_agent})
              </p>
            )}
            {!view && <TableMetaLine table={tableData} />}
          </div>
          <div className="flex flex-wrap gap-2">
            {!view && (
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={() =>
                  openInWorksheet(alterTemplate(schema, table, catalog))
                }
              >
                <Pencil className="size-3" />
                Alter table
              </Button>
            )}
            <Button
              variant="outline"
              size="sm"
              className="h-7 gap-1.5 text-xs"
              onClick={() =>
                openInWorksheet(selectTemplate(schema, table, catalog))
              }
            >
              <ExternalLink className="size-3" />
              {view ? "Query this view" : "Query this table"}
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="h-7 gap-1.5 text-xs"
              onClick={() => setDropOpen(true)}
            >
              <Trash2 className="size-3" />
              Drop
            </Button>
          </div>
        </div>
      </div>

      {/* Side by side from md up. Below that the schema stacks above the
          tabs and the pair scrolls, because a 320px column beside the tabs
          leaves them a sliver on a phone. */}
      <div className="flex flex-1 flex-col gap-0 overflow-auto md:flex-row md:overflow-hidden">
        {/* Schema column */}
        <div className="max-h-48 w-full shrink-0 overflow-auto border-b border-[var(--border-subtle)] md:max-h-none md:w-80 md:border-b-0 md:border-r">
          <div className="px-4 py-3">
            <SectionLabel className="mb-2">Schema</SectionLabel>
            {tableData.columns_unavailable_reason && (
              <p className="mb-2 text-xs text-text-tertiary">
                {tableData.columns_unavailable_reason}
              </p>
            )}
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-[var(--border-subtle)]">
                  <th className="py-1 text-left text-xs font-medium text-text-secondary">
                    #
                  </th>
                  <th className="py-1 text-left text-xs font-medium text-text-secondary">
                    Column
                  </th>
                  <th className="py-1 text-left text-xs font-medium text-text-secondary">
                    Type
                  </th>
                  <th className="py-1 text-left text-xs font-medium text-text-secondary">
                    Null?
                  </th>
                </tr>
              </thead>
              <tbody>
                {tableData.columns.map((col) => (
                  <tr
                    key={col.name}
                    className="border-b border-[var(--border-subtle)]"
                  >
                    <td className="py-1 pr-2 font-mono text-xs text-text-tertiary font-tabular">
                      {col.position}
                    </td>
                    <td className="py-1 pr-2 font-mono text-xs text-text-primary">
                      {col.name}
                      {col.description && (
                        <span className="block font-sans text-text-tertiary">
                          {col.description}
                        </span>
                      )}
                    </td>
                    <td className="py-1 pr-2 text-xs text-[var(--text-type)]">
                      {col.type}
                    </td>
                    <td className="py-1 text-xs text-text-tertiary">
                      {col.nullable ? "Y" : "N"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Sample / History tabs */}
        <Tabs
          value={tab && tabs.includes(tab) ? tab : "sample"}
          onValueChange={(v) =>
            navigate({
              to: "/$ws/catalog/$catalog/$schema/$table",
              params: { ws, catalog, schema, table },
              search: (prev) => ({ ...prev, tab: v }),
              replace: true,
            })
          }
          className="flex min-h-[20rem] flex-1 flex-col overflow-hidden gap-0 md:min-h-0"
        >
          <TabsList className={detailTabsListClass}>
            <TabsTrigger value="sample">Sample</TabsTrigger>
            {view ? (
              <TabsTrigger value="definition">Definition</TabsTrigger>
            ) : (
              <>
                <TabsTrigger value="history">History</TabsTrigger>
                <TabsTrigger value="health">Health</TabsTrigger>
              </>
            )}
            <TabsTrigger value="lineage">Lineage</TabsTrigger>
            {!view && <TabsTrigger value="semantics">Semantics</TabsTrigger>}
            <TabsTrigger value="permissions">Permissions</TabsTrigger>
          </TabsList>
          <TabsContent
            value="sample"
            className="mt-0 flex flex-1 flex-col overflow-hidden"
          >
            <div className="border-b border-t border-[var(--border-subtle)] px-4 py-2 shrink-0">
              <SectionLabel>Sample (LIMIT 20)</SectionLabel>
            </div>
            <div className="flex-1 overflow-hidden">
              {sampleDenied ? (
                <div className="flex h-full items-center justify-center p-6 text-center">
                  <p className="max-w-sm text-sm text-text-tertiary">
                    You have <strong>metadata</strong> access to this{" "}
                    {view ? "view" : "table"} — you can see its structure, but
                    previewing rows requires <strong>reader</strong> access. Ask
                    a workspace owner to grant it.
                  </p>
                </div>
              ) : (
                <ResultsTable
                  columns={sampleData?.columns ?? []}
                  columnSchema={sampleData?.column_schema}
                  rows={sampleData?.rows ?? []}
                  total={sampleData?.total ?? 0}
                  isLoading={sampleLoading}
                  error={sampleErrorMessage}
                  errorTitle="Can't preview this table"
                  errorActions={
                    sampleNeedsCompute ? (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => requestCompute(sampleError.message)}
                      >
                        Start compute
                      </Button>
                    ) : undefined
                  }
                />
              )}
            </div>
          </TabsContent>
          <TabsContent
            value="definition"
            className="mt-0 flex-1 overflow-auto border-t border-[var(--border-subtle)] px-4 py-3"
          >
            {tableData.view_definition ? (
              <pre className="whitespace-pre-wrap break-words font-mono text-xs text-text-primary">
                {tableData.view_definition}
              </pre>
            ) : (
              <p className="text-sm text-text-tertiary">
                The SQL of this view is not shown. Reading it needs{" "}
                <strong>reader</strong> access on the view.
              </p>
            )}
          </TabsContent>
          <TabsContent
            value="history"
            className="mt-0 flex flex-1 flex-col overflow-hidden border-t border-[var(--border-subtle)]"
          >
            <SnapshotHistoryPanel
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
              onQuery={openInWorksheet}
            />
          </TabsContent>
          <TabsContent
            value="health"
            className="mt-0 flex flex-1 flex-col overflow-hidden border-t border-[var(--border-subtle)]"
          >
            <TableHealthPanel
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
            />
          </TabsContent>
          <TabsContent
            value="lineage"
            className="mt-0 flex flex-1 flex-col overflow-hidden border-t border-[var(--border-subtle)]"
          >
            <LineagePanel
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
            />
          </TabsContent>
          <TabsContent
            value="semantics"
            className="mt-0 flex flex-1 flex-col overflow-auto border-t border-[var(--border-subtle)]"
          >
            <SemanticPanel
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
            />
          </TabsContent>
          <TabsContent
            value="permissions"
            className="mt-0 flex flex-1 flex-col overflow-auto border-t border-[var(--border-subtle)]"
          >
            <PermissionsPanel
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
            />
          </TabsContent>
        </Tabs>
      </div>

      <ConfirmDropDialog
        open={dropOpen}
        onOpenChange={setDropOpen}
        kind={view ? "view" : "table"}
        name={table}
        pending={deleteTable.isPending || deleteView.isPending}
        warning={
          !view && (
            <BrokenByDropWarning
              ws={ws}
              catalog={catalog}
              schema={schema}
              table={table}
            />
          )
        }
        onConfirm={async () => {
          await (view ? deleteView : deleteTable).mutateAsync(table);
          toast.success(`Dropped ${schema}.${table}`);
          navigate({ to: "/$ws/catalog", params: { ws } });
        }}
      />
    </div>
  );
}

export function CatalogPage() {
  const params = useParams({ strict: false });
  const ws = params.ws as string;
  const catalog = params.catalog as string | undefined;
  const schema = params.schema as string | undefined;
  const table = params.table as string | undefined;
  const search = useSearch({ strict: false });
  const tab = typeof search.tab === "string" ? search.tab : undefined;
  const navigate = useNavigate();
  const { data: workspace } = useWorkspace(ws);
  // Known before any pane is chosen: a pane for one of the workspace's catalogs
  // would ask for a `duckhaven` catalog the workspace does not have.
  const { data: system, isLoading: systemLoading } = useSystemCatalog(ws);
  const isSystem = Boolean(catalog) && catalog === system?.catalog;
  useDocumentTitle(table ?? schema ?? catalog ?? "Catalog");
  // Below md the tree and the selected object's detail cannot share a row, so
  // it is one or the other: the tree until something is picked, then the
  // detail with a way back to the tree.
  const isMobile = useMediaQuery("(max-width: 767px)");
  const showTree = !isMobile || !catalog;
  const showDetail = !isMobile || Boolean(catalog);
  // Only relevant on the bare landing state (nothing selected yet) — no need
  // to read localStorage on every render once a catalog/schema/table is picked.
  const recentlyViewed = !catalog
    ? getRecentlyViewed(ws).filter(isRoutableEntry)
    : [];

  return (
    <div className="flex h-full flex-col">
      {/* The worksheet's top row, rebuilt: a title cell exactly as wide as the
          tree (where the worksheet has its Worksheets | Catalog switch), then
          the selected object's path (where it has its tabs). The tree sits at
          the same place on both pages, so moving between them never shifts
          it. */}
      <div className="flex h-9 shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]">
        <div
          className={cn(
            "flex shrink-0 items-center gap-1 border-r border-[var(--border-subtle)]",
            isMobile ? "pl-1 pr-3" : "w-[280px] px-4",
          )}
        >
          {isMobile && catalog && (
            <Button
              variant="ghost"
              size="icon"
              className="size-7"
              aria-label="Back to catalog tree"
              onClick={() => navigate({ to: "/$ws/catalog", params: { ws } })}
            >
              <ChevronLeft className="size-4" />
            </Button>
          )}
          <h1 className="text-sm font-semibold">Catalog</h1>
        </div>
        {catalog && (
          <Breadcrumb
            className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap px-4"
            items={[
              { label: ws, emphasis: true },
              { label: catalog, emphasis: !schema },
              ...(schema ? [{ label: schema, emphasis: !table }] : []),
              ...(table ? [{ label: table, emphasis: true }] : []),
            ]}
          />
        )}
      </div>
      <div className="flex flex-1 overflow-hidden">
        {/* Catalog tree — the same component the worksheet sidebar uses.
            Fixed at 280px to match the worksheet's resizable sidebar's
            default width, so the two don't visibly jump between pages. */}
        {showTree && (
          <div className="w-full shrink-0 overflow-hidden border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] md:w-[280px]">
            <CatalogTree
              ws={ws}
              workspaceName={workspace?.name}
              onCatalogClick={(c) =>
                navigate({
                  to: "/$ws/catalog/$catalog",
                  params: { ws, catalog: c },
                })
              }
              onSchemaClick={(c, s) =>
                navigate({
                  to: "/$ws/catalog/$catalog/$schema",
                  params: { ws, catalog: c, schema: s },
                })
              }
              onTableClick={(c, s, t) =>
                navigate({
                  to: "/$ws/catalog/$catalog/$schema/$table",
                  params: { ws, catalog: c, schema: s, table: t },
                })
              }
              onSystemTableClick={(c, s, t) =>
                navigate({
                  to: "/$ws/catalog/$catalog/$schema/$table",
                  params: { ws, catalog: c, schema: s, table: t },
                })
              }
            />
          </div>
        )}

        {showDetail && (
          <div className="min-w-0 flex-1 overflow-hidden">
            {catalog && systemLoading ? (
              <div className="flex h-full flex-col gap-4 p-6">
                <Skeleton className="h-8 w-64 animate-shimmer rounded" />
                <Skeleton className="h-24 w-full animate-shimmer rounded" />
              </div>
            ) : isSystem && system && schema && table ? (
              <SystemTableDetail
                ws={ws}
                system={system}
                schema={schema}
                table={table}
              />
            ) : isSystem && system && schema ? (
              <SystemSchemaDetail system={system} schema={schema} />
            ) : isSystem && system ? (
              <SystemCatalogDetail system={system} />
            ) : catalog && schema && table ? (
              <TableDetail
                ws={ws}
                catalog={catalog}
                schema={schema}
                table={table}
                tab={tab}
              />
            ) : catalog && schema ? (
              <SchemaDetail ws={ws} catalog={catalog} schema={schema} />
            ) : catalog ? (
              <CatalogDetail ws={ws} catalog={catalog} />
            ) : recentlyViewed.length > 0 ? (
              <div className="flex h-full flex-col gap-2 overflow-auto p-4">
                <SectionLabel>Recently viewed</SectionLabel>
                <div className="max-w-sm space-y-0.5">
                  {recentlyViewed.map((r) => (
                    <button
                      key={`recent-${r.type}-${r.catalog}-${r.schema}-${r.name}`}
                      type="button"
                      onClick={() =>
                        navigate({
                          to: objectPath(ws, {
                            type: r.type,
                            catalog: r.catalog,
                            schema_name: r.schema,
                            name: r.name,
                          }),
                        } as Parameters<typeof navigate>[0])
                      }
                      className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-text-primary hover:bg-accent"
                    >
                      <Clock className="size-4 shrink-0 text-text-secondary" />
                      <span className="truncate">{r.name}</span>
                      <span className="ml-auto truncate text-2xs text-text-tertiary">
                        {r.catalog}.{r.schema}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="flex h-full items-center justify-center text-sm text-text-tertiary">
                Select a catalog, schema, or table to view its details.
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
