import { createContext, useContext, useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  ChevronRight,
  ChevronDown,
  ChevronsDownUp,
  Loader2,
  Table2,
  Layers,
  Book,
  Lock,
  RefreshCw,
  Plus,
  Link2,
  Info,
  Shield,
} from "lucide-react";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from "@/components/ui/hover-card";
import { useSchemas, useTable, useTables } from "@/queries/schemas";
import { useCatalogObjectSearch } from "@/queries/search";
import { useSystemCatalog } from "@/queries/systemCatalog";
import { searchSystemCatalog } from "@/features/catalog/systemSearch";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { usePersistedSet } from "@/hooks/usePersistedSet";
import { useRefreshCatalogStats } from "@/queries/schemas.mutations";
import {
  useCatalogs,
  useDetachCatalog,
  useDropCatalog,
} from "@/queries/catalogs";
import { CatalogNodeMenu } from "@/features/catalog/CatalogNodeMenu";
import { CreateSchemaDialog } from "@/features/catalog/CreateSchemaDialog";
import { PermissionsDialog } from "@/features/catalog/PermissionsDialog";
import {
  AttachCatalogDialog,
  CreateCatalogDialog,
} from "@/features/catalog/CatalogDialogs";
import {
  CatalogInfoDialog,
  backendLabel,
} from "@/features/catalog/CatalogInfoDialog";
import { StorageIcon } from "@/components/app/StorageIcon";
import type { BackendKind } from "@/types/storage-backend";
import { formatTableSize } from "@/features/catalog/tableSize";
import { isView } from "@/features/catalog/relation";
import { ViewIcon } from "@/features/catalog/ViewIcon";
import { cn, formatRowCount } from "@/utils";
import type { Catalog, CatalogTable } from "@/types/catalog";
import type { SearchResult } from "@/types/search";
import type { SystemCatalog, SystemTable } from "@/types/systemCatalog";
import { SectionLabel } from "@/components/ui/section-label";
import { isComputeRequired } from "@/features/compute/computeRequest";

// Which nodes are expanded, shared by every node in one tree and remembered per
// workspace in this browser. Everything starts collapsed: an expanded default
// catalog is one more thing to close before finding what you came for.
interface TreeExpansion {
  isOpen: (id: string) => boolean;
  toggle: (id: string) => void;
}

const TreeExpansionContext = createContext<TreeExpansion>({
  isOpen: () => false,
  toggle: () => {},
});

const nodeId = {
  catalog: (c: string) => `c:${c}`,
  schema: (c: string, s: string) => `s:${c}.${s}`,
  table: (c: string, s: string, t: string) => `t:${c}.${s}.${t}`,
  infoSchema: (c: string) => `i:${c}`,
};

function useNodeOpen(id: string): [boolean, () => void] {
  const { isOpen, toggle } = useContext(TreeExpansionContext);
  return [isOpen(id), () => toggle(id)];
}

// Marks where the search text occurs in a name.
function Highlight({ text, needle }: { text: string; needle: string }) {
  const at = needle ? text.toLowerCase().indexOf(needle.toLowerCase()) : -1;
  if (at < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, at)}
      <mark className="rounded-sm bg-[color-mix(in_oklab,var(--brand-yellow)_45%,transparent)] text-inherit">
        {text.slice(at, at + needle.length)}
      </mark>
      {text.slice(at + needle.length)}
    </>
  );
}

// A table's row count, preferring the exact (explicitly refreshed) count and
// falling back to the free snapshot-summary estimate, with a "~" marking the
// less-precise value so the hover card never implies false precision.
function displayRowCount(table: CatalogTable): string | null {
  if (table.row_count != null) return formatRowCount(table.row_count);
  if (table.row_count_estimate != null) {
    return `~${formatRowCount(table.row_count_estimate)}`;
  }
  return null;
}

interface TableHoverCardProps {
  ws: string;
  catalog: string;
  schemaName: string;
  table: CatalogTable;
  detail: CatalogTable | undefined;
  isLoading: boolean;
}

function TableHoverCard({
  ws,
  catalog,
  schemaName,
  table,
  detail,
  isLoading,
}: TableHoverCardProps) {
  // Sourced from `detail` only (not the row's own list-level `row_count`,
  // even though it's often already known) so every stat in the card arrives
  // together once the detail fetch resolves, instead of "Rows" alone
  // flashing in ahead of the loading skeleton for the rest.
  const rows = detail ? displayRowCount(detail) : null;
  const view = isView(table);
  return (
    <HoverCardContent side="right" align="start" className="w-64 text-xs">
      <div className="space-y-2">
        <div>
          <p className="truncate font-mono text-sm font-medium text-text-primary">
            {table.name}
          </p>
          <p className="truncate text-2xs text-text-tertiary">
            {catalog}.{schemaName}
          </p>
        </div>
        {view ? (
          // Nothing more is known of a view without asking an engine, which
          // hovering over it should not do.
          <p className="text-text-secondary">View</p>
        ) : isLoading ? (
          <div className="space-y-1.5">
            <Skeleton className="h-3 w-full animate-shimmer rounded" />
            <Skeleton className="h-3 w-2/3 animate-shimmer rounded" />
          </div>
        ) : (
          <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 text-text-secondary">
            <dt className="text-text-tertiary">Rows</dt>
            <dd className="truncate text-right font-mono font-tabular">
              {rows ?? "—"}
            </dd>
            <dt className="text-text-tertiary">Size</dt>
            <dd className="truncate text-right font-mono font-tabular">
              {detail ? formatTableSize(detail) : "—"}
            </dd>
            <dt className="text-text-tertiary">Columns</dt>
            <dd className="truncate text-right font-mono font-tabular">
              {detail?.columns.length ?? "—"}
            </dd>
            <dt className="text-text-tertiary">Format</dt>
            <dd className="truncate text-right">{detail?.format ?? "—"}</dd>
            {/* Known only for tables written through DuckHaven; a row of
                dashes for everything else says nothing. */}
            {detail?.owner && (
              <>
                <dt className="text-text-tertiary">Owner</dt>
                <dd className="truncate text-right">{detail.owner}</dd>
              </>
            )}
            {detail?.last_write_at && (
              <>
                <dt className="text-text-tertiary">Last write</dt>
                <dd className="truncate text-right">
                  {new Date(detail.last_write_at).toLocaleString()}
                </dd>
              </>
            )}
          </dl>
        )}
        {/* Reach the rest of the object-detail experience without abandoning
            whatever's in progress here — worksheet tabs/SQL persist to
            storage independently of this navigation, so nothing is lost. */}
        <div className="flex items-center gap-3 border-t border-[var(--border-subtle)] pt-2 text-2xs">
          <Link
            to="/$ws/catalog/$catalog/$schema/$table"
            params={{ ws, catalog, schema: schemaName, table: table.name }}
            className="text-[var(--link)] hover:underline"
          >
            View details ↗
          </Link>
          <Link
            to="/$ws/catalog/$catalog/$schema/$table"
            params={{ ws, catalog, schema: schemaName, table: table.name }}
            search={{ tab: "lineage" }}
            className="text-[var(--link)] hover:underline"
          >
            Lineage
          </Link>
          <Link
            to="/$ws/catalog/$catalog/$schema/$table"
            params={{ ws, catalog, schema: schemaName, table: table.name }}
            search={{ tab: "permissions" }}
            className="text-[var(--link)] hover:underline"
          >
            Permissions
          </Link>
        </div>
      </div>
    </HoverCardContent>
  );
}

interface TableNodeProps {
  ws: string;
  catalog: string;
  schemaName: string;
  table: CatalogTable;
  onTableClick: (catalog: string, schema: string, table: string) => void;
  // Search text to mark in the name, in search results.
  highlight?: string;
}

function TableNode({
  ws,
  catalog,
  schemaName,
  table,
  onTableClick,
  highlight = "",
}: TableNodeProps) {
  const [open, toggleOpen] = useNodeOpen(
    nodeId.table(catalog, schemaName, table.name),
  );
  const [hovered, setHovered] = useState(false);
  const view = isView(table);
  // Columns are not in the table-list payload, so fetch detail lazily on expand
  // or hover; the shared query key dedupes the two. A view's detail runs a query
  // to describe it, so only expanding one asks.
  const { data, isLoading } = useTable(
    ws,
    catalog,
    schemaName,
    open || (hovered && !view) ? table.name : "",
  );
  const columns = data?.columns ?? [];

  return (
    <div>
      <HoverCard openDelay={400}>
        <CatalogNodeMenu
          ws={ws}
          catalog={catalog}
          node={{ kind: "table", schema: schemaName, table: table.name, view }}
        >
          {/* HoverCardTrigger's `asChild` must land directly on the real DOM
              node (CatalogNodeMenu doesn't forward extra props anywhere) —
              nested inside CatalogNodeMenu's own `asChild` ContextMenuTrigger,
              which clones this already-composed element in turn. */}
          <HoverCardTrigger
            asChild
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
          >
            <div className="flex w-full items-center rounded text-text-secondary hover:bg-accent hover:text-text-primary">
              <button
                type="button"
                onClick={toggleOpen}
                className="shrink-0 rounded p-1 text-text-tertiary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
                aria-expanded={open}
                aria-label={open ? "Hide columns" : "Show columns"}
              >
                {open ? (
                  <ChevronDown className="size-3" />
                ) : (
                  <ChevronRight className="size-3" />
                )}
              </button>
              <button
                type="button"
                onClick={() => onTableClick(catalog, schemaName, table.name)}
                draggable
                onDragStart={(e) => {
                  e.dataTransfer.setData(
                    "text/plain",
                    `${catalog}.${schemaName}.${table.name}`,
                  );
                  e.dataTransfer.effectAllowed = "copy";
                }}
                className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-1.5 text-sm cursor-grab focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)] active:cursor-grabbing"
              >
                {view ? (
                  <ViewIcon
                    className="size-3.5 shrink-0 text-text-tertiary"
                    aria-label="View"
                  />
                ) : (
                  <Table2 className="size-3.5 shrink-0 text-text-tertiary" />
                )}
                <span className="truncate">
                  <Highlight text={table.name} needle={highlight} />
                </span>
                {table.row_count != null && (
                  <span className="ml-auto font-mono text-2xs text-text-tertiary font-tabular">
                    {formatRowCount(table.row_count)}
                  </span>
                )}
              </button>
            </div>
          </HoverCardTrigger>
        </CatalogNodeMenu>
        <TableHoverCard
          ws={ws}
          catalog={catalog}
          schemaName={schemaName}
          table={table}
          detail={data}
          isLoading={isLoading}
        />
      </HoverCard>

      {open && (
        <div className="ml-4 border-l border-[var(--border-subtle)] pl-2">
          {isLoading ? (
            Array.from({ length: 3 }).map((_, i) => (
              <Skeleton
                key={i}
                className="my-1 h-4 w-full animate-shimmer rounded"
              />
            ))
          ) : columns.length === 0 ? (
            <p className="px-1.5 py-1 text-2xs text-text-tertiary">
              {data?.columns_unavailable_reason ?? "No columns."}
            </p>
          ) : (
            columns.map((col) => (
              <div
                key={col.name}
                className="flex items-center gap-1.5 px-1.5 py-0.5 text-xs"
                title={`${col.name} ${col.type}${col.nullable ? "" : " · not null"}`}
              >
                <span className="truncate font-mono text-text-secondary">
                  {col.name}
                </span>
                <span className="ml-auto min-w-0 max-w-[50%] truncate font-mono text-2xs text-[var(--text-type)]">
                  {col.type}
                </span>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

interface SchemaNodeProps {
  ws: string;
  catalog: string;
  schemaName: string;
  onTableClick: (catalog: string, schema: string, table: string) => void;
  onSchemaClick?: (catalog: string, schema: string) => void;
}

function SchemaNode({
  ws,
  catalog,
  schemaName,
  onTableClick,
  onSchemaClick,
}: SchemaNodeProps) {
  const [open, toggleOpen] = useNodeOpen(nodeId.schema(catalog, schemaName));
  const { data: tables, isLoading } = useTables(
    ws,
    catalog,
    open ? schemaName : "",
  );

  return (
    <div>
      <CatalogNodeMenu
        ws={ws}
        catalog={catalog}
        node={{ kind: "schema", schema: schemaName }}
      >
        <div className="flex w-full items-center rounded text-sm font-medium text-text-primary hover:bg-accent">
          <button
            type="button"
            onClick={toggleOpen}
            className="shrink-0 rounded p-1 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
            aria-expanded={open}
            aria-label={open ? "Collapse schema" : "Expand schema"}
          >
            {open ? (
              <ChevronDown className="size-3.5 shrink-0" />
            ) : (
              <ChevronRight className="size-3.5 shrink-0" />
            )}
          </button>
          <button
            type="button"
            onClick={() =>
              onSchemaClick ? onSchemaClick(catalog, schemaName) : toggleOpen()
            }
            className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-2 focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
          >
            <Layers className="size-3.5 shrink-0 text-[var(--brand-maya-blue)]" />
            <span className="truncate">{schemaName}</span>
          </button>
        </div>
      </CatalogNodeMenu>

      {open && (
        <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
          {isLoading
            ? Array.from({ length: 2 }).map((_, i) => (
                <Skeleton
                  key={i}
                  className="my-1 h-5 w-full animate-shimmer rounded"
                />
              ))
            : (tables ?? []).map((table) => (
                <TableNode
                  key={table.name}
                  ws={ws}
                  catalog={catalog}
                  schemaName={schemaName}
                  table={table}
                  onTableClick={onTableClick}
                />
              ))}
        </div>
      )}
    </div>
  );
}

// The built-in read-only DuckDB `information_schema`, surfaced as a virtual
// node. The views listed are the ones DuckHaven supports — see
// docs/reference/sql-support.md.
const INFORMATION_SCHEMA = "information_schema";
// `columns` is absent deliberately: DuckDB cannot introspect columns through it
// for an attached Iceberg relation, so it would seed a query that looks broken.
// Column detail comes from `DESCRIBE` or clicking a table.
const INFORMATION_SCHEMA_VIEWS = ["schemata", "tables", "views"] as const;

interface InformationSchemaNodeProps {
  catalog: string;
  onMetaViewClick?: (catalog: string, view: string) => void;
}

// Virtual, read-only `information_schema` node: always present, never writable.
// Clicking a view seeds a scoped query when a handler is provided (worksheet
// sidebar); elsewhere the views are display-only.
function InformationSchemaNode({
  catalog,
  onMetaViewClick,
}: InformationSchemaNodeProps) {
  const [open, toggleOpen] = useNodeOpen(nodeId.infoSchema(catalog));
  const views = INFORMATION_SCHEMA_VIEWS;

  return (
    <div>
      {/* Laid out like a schema row (chevron column, then icon and name) so it
          lines up with its siblings; the badge never shrinks or wraps. */}
      <button
        type="button"
        onClick={toggleOpen}
        className="flex w-full items-center rounded text-sm font-medium text-text-primary hover:bg-accent focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
        aria-expanded={open}
        title="Built-in, read-only metadata schema"
      >
        <span className="shrink-0 p-1 text-text-secondary">
          {open ? (
            <ChevronDown className="size-3.5" />
          ) : (
            <ChevronRight className="size-3.5" />
          )}
        </span>
        <span className="flex min-w-0 flex-1 items-center gap-1.5 py-1 pr-2">
          <Layers className="size-3.5 shrink-0 text-[var(--brand-maya-blue)]" />
          <span className="truncate">{INFORMATION_SCHEMA}</span>
          <span className="ml-auto flex shrink-0 items-center gap-0.5 whitespace-nowrap rounded bg-accent px-1 text-2xs font-normal text-text-tertiary">
            <Lock className="size-2.5" />
            read-only
          </span>
        </span>
      </button>

      {open && (
        <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
          {views.map((view) => (
            <button
              key={view}
              type="button"
              disabled={!onMetaViewClick}
              onClick={() => onMetaViewClick?.(catalog, view)}
              draggable
              onDragStart={(e) => {
                e.dataTransfer.setData(
                  "text/plain",
                  `${INFORMATION_SCHEMA}.${view}`,
                );
                e.dataTransfer.effectAllowed = "copy";
              }}
              className="flex w-full items-center gap-1.5 rounded py-1 pr-1.5 pl-1.5 text-sm text-text-secondary cursor-grab hover:bg-accent hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)] active:cursor-grabbing disabled:cursor-default disabled:hover:bg-transparent"
            >
              <Table2 className="size-3.5 shrink-0 text-text-tertiary" />
              <span className="truncate">{view}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

interface CatalogNodeProps {
  ws: string;
  catalog: Catalog;
  onTableClick: (catalog: string, schema: string, table: string) => void;
  onMetaViewClick?: (catalog: string, view: string) => void;
  onCatalogClick?: (catalog: string) => void;
  onSchemaClick?: (catalog: string, schema: string) => void;
}

function CatalogNode({
  ws,
  catalog,
  onTableClick,
  onMetaViewClick,
  onCatalogClick,
  onSchemaClick,
}: CatalogNodeProps) {
  const [open, toggleOpen] = useNodeOpen(nodeId.catalog(catalog.slug));
  const [createSchemaOpen, setCreateSchemaOpen] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [permsOpen, setPermsOpen] = useState(false);
  const { data: schemas, isLoading } = useSchemas(ws, open ? catalog.slug : "");
  const detach = useDetachCatalog(ws);
  const drop = useDropCatalog(ws);
  // A catalog attached to more than this workspace cannot be dropped from here.
  const shared = (catalog.attached_workspaces ?? 1) > 1;

  async function handleDetach() {
    try {
      await detach.mutateAsync(catalog.slug);
      toast.success(`Detached ${catalog.slug}`);
    } catch {
      toast.error(`Couldn't detach ${catalog.slug}`);
    }
  }

  async function handleDrop() {
    try {
      await drop.mutateAsync(catalog.id);
      toast.success(`Dropped catalog ${catalog.slug}`);
    } catch {
      toast.error(
        `Couldn't drop ${catalog.slug} — detach it everywhere first.`,
      );
    }
  }

  return (
    <div>
      <ContextMenu>
        <ContextMenuTrigger asChild>
          <div className="flex w-full items-center rounded text-sm font-semibold text-text-primary hover:bg-accent">
            <button
              type="button"
              onClick={toggleOpen}
              className="shrink-0 rounded p-1 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
              aria-expanded={open}
              aria-label={open ? "Collapse catalog" : "Expand catalog"}
            >
              {open ? (
                <ChevronDown className="size-3.5 shrink-0" />
              ) : (
                <ChevronRight className="size-3.5 shrink-0" />
              )}
            </button>
            <button
              type="button"
              onClick={() =>
                onCatalogClick ? onCatalogClick(catalog.slug) : toggleOpen()
              }
              className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-2 focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
            >
              <Book className="size-3.5 shrink-0 text-[var(--brand-slate-blue)]" />
              <span className="truncate">{catalog.slug}</span>
              {/* Storage-backend indicator: which object store this catalog lives on. */}
              <span
                className="ml-1 inline-flex shrink-0"
                title={`Storage: ${backendLabel(catalog.storage_backend_kind)}`}
              >
                <StorageIcon
                  kind={catalog.storage_backend_kind as BackendKind}
                  className="size-3 text-text-tertiary"
                />
              </span>
              {catalog.access_mode === "scoped" && (
                <span className="ml-1 shrink-0 whitespace-nowrap rounded bg-accent px-1 text-2xs font-normal text-text-tertiary">
                  scoped
                </span>
              )}
              {catalog.is_default && (
                <span className="ml-1 shrink-0 whitespace-nowrap rounded bg-accent px-1 text-2xs font-normal text-text-tertiary">
                  default
                </span>
              )}
            </button>
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent>
          <ContextMenuItem onSelect={() => setInfoOpen(true)}>
            <Info />
            Catalog information
          </ContextMenuItem>
          <ContextMenuSeparator />
          <ContextMenuItem onSelect={() => setCreateSchemaOpen(true)}>
            <Plus />
            Create schema
          </ContextMenuItem>
          <ContextMenuItem onSelect={() => setPermsOpen(true)}>
            <Shield />
            Permissions…
          </ContextMenuItem>
          <ContextMenuSeparator />
          <ContextMenuItem onSelect={handleDetach}>
            <Link2 />
            Detach from workspace
          </ContextMenuItem>
          <ContextMenuItem destructive disabled={shared} onSelect={handleDrop}>
            <Table2 />
            {shared ? "Drop (shared — detach first)" : "Drop catalog"}
          </ContextMenuItem>
        </ContextMenuContent>
      </ContextMenu>

      {open && (
        <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
          {isLoading ? (
            Array.from({ length: 2 }).map((_, i) => (
              <Skeleton
                key={i}
                className="my-1 h-5 w-full animate-shimmer rounded"
              />
            ))
          ) : (
            <>
              {schemas?.length === 0 && (
                <p className="px-2 py-1 text-2xs text-text-tertiary">
                  No user schemas.
                </p>
              )}
              {schemas?.map((s) => (
                <SchemaNode
                  key={s.name}
                  ws={ws}
                  catalog={catalog.slug}
                  schemaName={s.name}
                  onTableClick={onTableClick}
                  onSchemaClick={onSchemaClick}
                />
              ))}
              {/* Read-only metadata schema (virtual). Hidden for a scoped
                  catalog: DuckDB computes these views across every attachment
                  and cannot filter them by grant, so querying them is rejected
                  there — offering the node would only lead to an error. The
                  tree itself is the grant-filtered way to browse. */}
              {catalog.access_mode !== "scoped" && (
                <InformationSchemaNode
                  catalog={catalog.slug}
                  onMetaViewClick={onMetaViewClick}
                />
              )}
            </>
          )}
        </div>
      )}

      <CreateSchemaDialog
        ws={ws}
        catalog={catalog.slug}
        open={createSchemaOpen}
        onOpenChange={setCreateSchemaOpen}
      />
      <CatalogInfoDialog
        catalog={catalog}
        open={infoOpen}
        onOpenChange={setInfoOpen}
      />
      <PermissionsDialog
        ws={ws}
        catalog={catalog.slug}
        open={permsOpen}
        onOpenChange={setPermsOpen}
      />
    </div>
  );
}

// The `duckhaven` system catalog: read-only tables about the deployment itself,
// each needing its own permission, so it shows only the tables the server lists
// for this caller. It is not one of the workspace's catalogs, so it has no menu,
// and its detail panes are its own (`SystemCatalogDetail`).
interface SystemCatalogNodeProps {
  system: SystemCatalog;
  onTableClick?: (catalog: string, schema: string, table: string) => void;
  onCatalogClick?: (catalog: string) => void;
  onSchemaClick?: (catalog: string, schema: string) => void;
}

function SystemCatalogNode({
  system,
  onTableClick,
  onCatalogClick,
  onSchemaClick,
}: SystemCatalogNodeProps) {
  const [open, toggleOpen] = useNodeOpen(nodeId.catalog(system.catalog));
  const schemas = useMemo(() => {
    const bySchema = new Map<string, SystemTable[]>();
    for (const t of system.tables) {
      bySchema.set(t.schema_name, [...(bySchema.get(t.schema_name) ?? []), t]);
    }
    return [...bySchema];
  }, [system.tables]);

  return (
    <div>
      <div className="flex w-full items-center rounded text-sm font-semibold text-text-primary hover:bg-accent">
        <button
          type="button"
          onClick={toggleOpen}
          className="shrink-0 rounded p-1 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
          aria-expanded={open}
          aria-label={open ? "Collapse catalog" : "Expand catalog"}
        >
          {open ? (
            <ChevronDown className="size-3.5 shrink-0" />
          ) : (
            <ChevronRight className="size-3.5 shrink-0" />
          )}
        </button>
        <button
          type="button"
          onClick={() =>
            onCatalogClick ? onCatalogClick(system.catalog) : toggleOpen()
          }
          title="Built-in and read-only: DuckHaven's own records, the tables you may read"
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-2 focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
        >
          <Book className="size-3.5 shrink-0 text-[var(--brand-slate-blue)]" />
          <span className="truncate">{system.catalog}</span>
          {system.available ? (
            <span className="ml-auto flex shrink-0 items-center gap-0.5 whitespace-nowrap rounded bg-accent px-1 text-2xs font-normal text-text-tertiary">
              <Lock className="size-2.5" />
              system
            </span>
          ) : (
            <span
              className="ml-auto shrink-0 whitespace-nowrap rounded bg-accent px-1 text-2xs font-normal text-text-tertiary"
              title="Its database cannot be reached, so a query on it fails"
            >
              unavailable
            </span>
          )}
        </button>
      </div>

      {open && (
        <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
          {schemas.map(([schemaName, tables]) => (
            <SystemSchemaNode
              key={schemaName}
              catalog={system.catalog}
              schemaName={schemaName}
              tables={tables}
              onTableClick={onTableClick}
              onSchemaClick={onSchemaClick}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface SystemSchemaNodeProps {
  catalog: string;
  schemaName: string;
  tables: SystemTable[];
  onTableClick?: (catalog: string, schema: string, table: string) => void;
  onSchemaClick?: (catalog: string, schema: string) => void;
}

function SystemSchemaNode({
  catalog,
  schemaName,
  tables,
  onTableClick,
  onSchemaClick,
}: SystemSchemaNodeProps) {
  const [open, toggleOpen] = useNodeOpen(nodeId.schema(catalog, schemaName));

  return (
    <div>
      <div className="flex w-full items-center rounded text-sm font-medium text-text-primary hover:bg-accent">
        <button
          type="button"
          onClick={toggleOpen}
          className="shrink-0 rounded p-1 text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
          aria-expanded={open}
          aria-label={open ? "Collapse schema" : "Expand schema"}
        >
          {open ? (
            <ChevronDown className="size-3.5 shrink-0" />
          ) : (
            <ChevronRight className="size-3.5 shrink-0" />
          )}
        </button>
        <button
          type="button"
          onClick={() =>
            onSchemaClick ? onSchemaClick(catalog, schemaName) : toggleOpen()
          }
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-2 focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
        >
          <Layers className="size-3.5 shrink-0 text-[var(--brand-maya-blue)]" />
          <span className="truncate">{schemaName}</span>
        </button>
      </div>

      {open && (
        <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
          {tables.map((table) => (
            <SystemTableNode
              key={table.name}
              catalog={catalog}
              table={table}
              onClick={onTableClick}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface SystemTableNodeProps {
  catalog: string;
  table: SystemTable;
  // Without it, clicking the name shows the columns.
  onClick?: (catalog: string, schema: string, table: string) => void;
}

function SystemTableNode({ catalog, table, onClick }: SystemTableNodeProps) {
  const [open, toggleOpen] = useNodeOpen(
    nodeId.table(catalog, table.schema_name, table.name),
  );
  const ref = `${catalog}.${table.schema_name}.${table.name}`;

  return (
    <div>
      <div className="flex w-full items-center rounded text-text-secondary hover:bg-accent hover:text-text-primary">
        <button
          type="button"
          onClick={toggleOpen}
          className="shrink-0 rounded p-1 text-text-tertiary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
          aria-expanded={open}
          aria-label={open ? "Hide columns" : "Show columns"}
        >
          {open ? (
            <ChevronDown className="size-3" />
          ) : (
            <ChevronRight className="size-3" />
          )}
        </button>
        <button
          type="button"
          onClick={() =>
            onClick
              ? onClick(catalog, table.schema_name, table.name)
              : toggleOpen()
          }
          draggable
          onDragStart={(e) => {
            e.dataTransfer.setData("text/plain", ref);
            e.dataTransfer.effectAllowed = "copy";
          }}
          title={`${table.description}: ${ref}`}
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 pr-1.5 text-sm cursor-grab focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)] active:cursor-grabbing"
        >
          <Table2 className="size-3.5 shrink-0 text-text-tertiary" />
          <span className="truncate">{table.name}</span>
        </button>
      </div>

      {open && (
        <div className="ml-4 border-l border-[var(--border-subtle)] pl-2">
          {table.columns.map((col) => (
            <div
              key={col.name}
              className="flex items-center gap-1.5 px-1.5 py-0.5 text-xs"
              title={`${col.name} ${col.type}`}
            >
              <span className="truncate font-mono text-text-secondary">
                {col.name}
              </span>
              <span className="ml-auto min-w-0 max-w-[50%] truncate font-mono text-2xs text-[var(--text-type)]">
                {col.type}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// Search needs at least this much text; one letter matches almost everything.
const MIN_SEARCH = 2;

interface SearchResultsTreeProps {
  ws: string;
  needle: string;
  results: SearchResult[];
  hasMore: boolean;
  onTableClick: (catalog: string, schema: string, table: string) => void;
  // The `duckhaven` system catalog, matched here: the server's search does not
  // cover it.
  system?: SystemCatalog;
  onSystemTableClick?: (catalog: string, schema: string, table: string) => void;
}

/**
 * Server-side search results laid out as the tree, with every path to a match
 * open — so a table in a catalog nobody expanded is found, not just the rows
 * already loaded.
 */
function SearchResultsTree({
  ws,
  needle,
  results,
  hasMore,
  onTableClick,
  system,
  onSystemTableClick,
}: SearchResultsTreeProps) {
  // First, as in the tree.
  const all = useMemo(
    () => [...searchSystemCatalog(system, needle), ...results],
    [system, needle, results],
  );
  const grouped = useMemo(() => {
    const byCatalog = new Map<
      string,
      Map<
        string,
        { name: string; tables: Pick<CatalogTable, "name" | "table_type">[] }
      >
    >();
    const schemasOf = (catalog: string) => {
      let schemas = byCatalog.get(catalog);
      if (!schemas) {
        schemas = new Map();
        byCatalog.set(catalog, schemas);
      }
      return schemas;
    };
    for (const r of all) {
      // A catalog matched by name is listed even with nothing under it.
      if (r.type === "catalog") {
        schemasOf(r.name);
        continue;
      }
      if (!r.catalog) continue;
      const schemas = schemasOf(r.catalog);
      if (r.type === "schema" || r.type === "table") {
        const schemaName = r.type === "schema" ? r.name : (r.schema_name ?? "");
        let schema = schemas.get(schemaName);
        if (!schema) {
          schema = { name: schemaName, tables: [] };
          schemas.set(schemaName, schema);
        }
        if (r.type === "table") {
          const table_type = r.table_type as CatalogTable["table_type"];
          schema.tables.push({ name: r.name, table_type });
        }
      }
    }
    return byCatalog;
  }, [all]);

  if (all.length === 0) {
    return (
      <p className="px-2 py-3 text-sm text-text-tertiary">
        No catalogs, schemas or tables match “{needle}”.
      </p>
    );
  }

  return (
    <div className="space-y-0.5" aria-label="Search results">
      {[...grouped].map(([catalog, schemas]) => (
        <div key={catalog}>
          <div className="flex items-center gap-1.5 px-1 py-1 text-sm font-semibold text-text-primary">
            <ChevronDown className="size-3.5 shrink-0 text-text-secondary" />
            <Book className="size-3.5 shrink-0 text-[var(--brand-slate-blue)]" />
            <span className="truncate">
              <Highlight text={catalog} needle={needle} />
            </span>
          </div>
          <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
            {[...schemas.values()].map((schema) => (
              <div key={schema.name}>
                <div className="flex items-center gap-1.5 px-1 py-1 text-sm font-medium text-text-primary">
                  <ChevronDown className="size-3.5 shrink-0 text-text-secondary" />
                  <Layers className="size-3.5 shrink-0 text-[var(--brand-maya-blue)]" />
                  <span className="truncate">
                    <Highlight text={schema.name} needle={needle} />
                  </span>
                </div>
                {schema.tables.length > 0 && (
                  <div className="ml-3 border-l border-[var(--border-subtle)] pl-2">
                    {schema.tables.map(({ name: table, table_type }) => {
                      const systemTable =
                        catalog === system?.catalog
                          ? system.tables.find(
                              (t) =>
                                t.schema_name === schema.name &&
                                t.name === table,
                            )
                          : undefined;
                      return systemTable ? (
                        <SystemTableNode
                          key={table}
                          catalog={catalog}
                          table={systemTable}
                          onClick={onSystemTableClick}
                        />
                      ) : (
                        <TableNode
                          key={table}
                          ws={ws}
                          catalog={catalog}
                          schemaName={schema.name}
                          // The list payload is not fetched in search mode; the
                          // hover card and columns load the detail on demand.
                          table={
                            {
                              name: table,
                              table_type,
                              row_count: null,
                            } as CatalogTable
                          }
                          onTableClick={onTableClick}
                          highlight={needle}
                        />
                      );
                    })}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      ))}
      {hasMore && (
        <p className="px-2 py-2 text-2xs text-text-tertiary">
          Showing the first {results.length} matches — refine the search to see
          the rest.
        </p>
      )}
    </div>
  );
}

interface CatalogTreeProps {
  ws: string;
  // Undefined while the workspace loads; the header shows a placeholder rather
  // than the slug, which then flips to the real name.
  workspaceName: string | undefined;
  onTableClick: (catalog: string, schema: string, table: string) => void;
  onMetaViewClick?: (catalog: string, view: string) => void;
  // When provided, clicking a catalog / schema label navigates to its detail
  // pane (catalog page); when omitted the label just expands the node
  // (worksheet sidebar).
  onCatalogClick?: (catalog: string) => void;
  onSchemaClick?: (catalog: string, schema: string) => void;
  // A table of the `duckhaven` system catalog; when omitted, clicking one shows
  // its columns.
  onSystemTableClick?: (catalog: string, schema: string, table: string) => void;
}

export function CatalogTree({
  ws,
  workspaceName,
  onTableClick,
  onMetaViewClick,
  onCatalogClick,
  onSchemaClick,
  onSystemTableClick,
}: CatalogTreeProps) {
  const [filter, setFilter] = useState("");
  const needle = useDebouncedValue(filter.trim(), 250);
  const searching = needle.length >= MIN_SEARCH;
  const search = useCatalogObjectSearch(ws, searching ? needle : "");
  const expanded = usePersistedSet(`dh-tree-expanded-${ws}`);
  const expansion = useMemo<TreeExpansion>(
    () => ({ isOpen: expanded.has, toggle: expanded.toggle }),
    [expanded.has, expanded.toggle],
  );
  const [createCatalogOpen, setCreateCatalogOpen] = useState(false);
  const [createSchemaOpen, setCreateSchemaOpen] = useState(false);
  const [attachCatalogOpen, setAttachCatalogOpen] = useState(false);
  const { data: catalogs, isLoading } = useCatalogs(ws);
  const { data: systemCatalog } = useSystemCatalog(ws);
  const refreshStats = useRefreshCatalogStats(ws);

  // Workspace-wide: the refresh endpoint is catalog-scoped, so probe every
  // attached catalog or siblings keep showing no row counts.
  async function handleRefresh() {
    const slugs = catalogs?.map((c) => c.slug) ?? [];
    if (slugs.length === 0) return;
    let failed: string[];
    try {
      ({ failed } = await refreshStats.mutateAsync(slugs));
    } catch (err) {
      // Needing compute opens the Start compute dialog instead.
      if (!isComputeRequired(err)) toast.error("Couldn't refresh row counts.");
      return;
    }
    if (failed.length === slugs.length) {
      toast.error("Couldn't refresh row counts.");
    } else if (failed.length > 0) {
      toast.error(`Couldn't refresh row counts for ${failed.join(", ")}.`);
    }
  }

  return (
    <TreeExpansionContext.Provider value={expansion}>
      <div className="flex h-full flex-col gap-2 p-2">
        <div className="relative">
          <Input
            placeholder="Search catalogs, schemas, tables…"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            className="h-7 pr-7 text-sm"
            aria-label="Search tables"
          />
          {searching && search.isFetching && (
            <Loader2
              className="absolute right-2 top-1/2 size-3.5 -translate-y-1/2 animate-spin text-text-tertiary"
              aria-label="Searching"
            />
          )}
        </div>

        <div className="flex-1 overflow-auto">
          <div className="mb-1 flex items-center justify-between gap-1 px-2 py-1">
            {workspaceName ? (
              <SectionLabel className="truncate">{workspaceName}</SectionLabel>
            ) : (
              <Skeleton className="h-3 w-24 animate-shimmer rounded" />
            )}
            <div className="flex shrink-0 items-center gap-0.5">
              <button
                type="button"
                onClick={expanded.clear}
                disabled={expanded.size === 0}
                title="Collapse all"
                aria-label="Collapse all"
                className="rounded p-1 text-text-secondary hover:bg-accent hover:text-text-primary disabled:opacity-40 disabled:hover:bg-transparent focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
              >
                <ChevronsDownUp className="size-3.5" />
              </button>
              <button
                type="button"
                onClick={handleRefresh}
                disabled={refreshStats.isPending}
                title="Refresh catalog"
                aria-label="Refresh catalog"
                className="rounded p-1 text-text-secondary hover:bg-accent hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
              >
                <RefreshCw
                  className={cn(
                    "size-3.5",
                    refreshStats.isPending && "animate-spin",
                  )}
                />
              </button>
              <button
                type="button"
                onClick={() => setAttachCatalogOpen(true)}
                title="Attach catalog"
                aria-label="Attach catalog"
                className="rounded p-1 text-text-secondary hover:bg-accent hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
              >
                <Link2 className="size-3.5" />
              </button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button
                    type="button"
                    title="Create"
                    aria-label="Create"
                    className="rounded p-1 text-text-secondary hover:bg-accent hover:text-text-primary focus-visible:outline-2 focus-visible:outline-[var(--brand-slate-blue)]"
                  >
                    <Plus className="size-3.5" />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => setCreateCatalogOpen(true)}>
                    <Book className="size-3.5" />
                    Create catalog
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => setCreateSchemaOpen(true)}>
                    <Layers className="size-3.5" />
                    Create schema
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </div>

          {searching ? (
            search.data ? (
              <SearchResultsTree
                ws={ws}
                needle={needle}
                results={search.data.items}
                hasMore={search.data.has_more}
                onTableClick={onTableClick}
                system={systemCatalog}
                onSystemTableClick={onSystemTableClick}
              />
            ) : search.isError ? (
              <p className="px-2 py-3 text-sm text-text-tertiary">
                Search failed. Try again.
              </p>
            ) : (
              <div className="space-y-1 px-1">
                {Array.from({ length: 3 }).map((_, i) => (
                  <Skeleton
                    key={i}
                    className="h-6 w-full animate-shimmer rounded"
                  />
                ))}
              </div>
            )
          ) : isLoading ? (
            <div className="space-y-1 px-1">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton
                  key={i}
                  className="h-6 w-full animate-shimmer rounded"
                />
              ))}
            </div>
          ) : (
            <div className="space-y-0.5">
              {/* First, ahead of the workspace's own catalogs, wherever they sort. */}
              {systemCatalog && systemCatalog.tables.length > 0 && (
                <SystemCatalogNode
                  system={systemCatalog}
                  onTableClick={onSystemTableClick}
                  onCatalogClick={onCatalogClick}
                  onSchemaClick={onSchemaClick}
                />
              )}
              {catalogs?.length === 0 && (
                <p className="px-2 py-3 text-sm text-text-tertiary">
                  No catalogs attached.
                </p>
              )}
              {catalogs?.map((c) => (
                <CatalogNode
                  key={c.id}
                  ws={ws}
                  catalog={c}
                  onTableClick={onTableClick}
                  onMetaViewClick={onMetaViewClick}
                  onCatalogClick={onCatalogClick}
                  onSchemaClick={onSchemaClick}
                />
              ))}
            </div>
          )}
        </div>

        <CreateCatalogDialog
          ws={ws}
          open={createCatalogOpen}
          onOpenChange={setCreateCatalogOpen}
        />
        <CreateSchemaDialog
          ws={ws}
          allowCatalogChoice
          open={createSchemaOpen}
          onOpenChange={setCreateSchemaOpen}
        />
        <AttachCatalogDialog
          ws={ws}
          attachedSlugs={(catalogs ?? []).map((c) => c.slug)}
          open={attachCatalogOpen}
          onOpenChange={setAttachCatalogOpen}
        />
      </div>
    </TreeExpansionContext.Provider>
  );
}
