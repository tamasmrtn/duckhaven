import { type ReactNode, useState } from "react";
import {
  Plus,
  Table2,
  Pencil,
  Trash2,
  ExternalLink,
  RefreshCw,
  Shield,
} from "lucide-react";
import { toast } from "sonner";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
  useDeleteTable,
  useDeleteView,
  useDropSchema,
  useRecountTable,
} from "@/queries/schemas.mutations";
import { CreateSchemaDialog } from "./CreateSchemaDialog";
import { CreateTableDialog } from "./CreateTableDialog";
import { ConfirmDropDialog } from "./ConfirmDropDialog";
import { PermissionsDialog } from "./PermissionsDialog";
import { alterTemplate, selectTemplate } from "./worksheetSql";
import { useOpenInWorksheet } from "@/features/worksheet/openInWorksheet";
import { isComputeRequired } from "@/features/compute/computeRequest";

export type CatalogNode =
  | { kind: "catalog" }
  | { kind: "schema"; schema: string }
  // A view is a table node with no way to alter or recount it.
  | { kind: "table"; schema: string; table: string; view?: boolean };

// Right-click DDL menu for a catalog node. Renders the appropriate actions for
// the node level and owns the create/drop dialogs. The same actions back both
// the catalog page and the worksheet sidebar tree.
export function CatalogNodeMenu({
  ws,
  catalog,
  node,
  children,
  onDropped,
}: {
  ws: string;
  catalog: string;
  node: CatalogNode;
  children: ReactNode;
  onDropped?: () => void;
}) {
  const [createSchemaOpen, setCreateSchemaOpen] = useState(false);
  const [createTableOpen, setCreateTableOpen] = useState(false);
  const [dropOpen, setDropOpen] = useState(false);
  const [permsOpen, setPermsOpen] = useState(false);

  const dropSchema = useDropSchema(ws, catalog);
  const deleteTable = useDeleteTable(
    ws,
    catalog,
    node.kind === "table" ? node.schema : "",
  );
  const deleteView = useDeleteView(
    ws,
    catalog,
    node.kind === "table" ? node.schema : "",
  );
  const recountTable = useRecountTable(
    ws,
    catalog,
    node.kind === "table" ? node.schema : "",
  );

  const openWorksheet = useOpenInWorksheet(ws);
  function openInWorksheet(sql: string) {
    void openWorksheet({
      sql,
      title: node.kind === "table" ? node.table : catalog,
    });
  }

  async function recount(table: string) {
    try {
      const { row_count } = await recountTable.mutateAsync(table);
      toast.success(
        row_count == null
          ? `Recounted ${table}`
          : `${table}: ${row_count.toLocaleString()} rows`,
      );
    } catch (err) {
      // Needing compute opens the Start compute dialog instead.
      if (!isComputeRequired(err)) toast.error(`Couldn't recount ${table}.`);
    }
  }

  return (
    <>
      <ContextMenu>
        <ContextMenuTrigger asChild>{children}</ContextMenuTrigger>
        <ContextMenuContent>
          {node.kind === "catalog" && (
            <ContextMenuItem onSelect={() => setCreateSchemaOpen(true)}>
              <Plus />
              Create schema
            </ContextMenuItem>
          )}
          {node.kind === "schema" && (
            <>
              <ContextMenuItem onSelect={() => setCreateTableOpen(true)}>
                <Table2 />
                Create table
              </ContextMenuItem>
              {catalog && (
                <ContextMenuItem onSelect={() => setPermsOpen(true)}>
                  <Shield />
                  Permissions…
                </ContextMenuItem>
              )}
              <ContextMenuSeparator />
              <ContextMenuItem destructive onSelect={() => setDropOpen(true)}>
                <Trash2 />
                Drop schema
              </ContextMenuItem>
            </>
          )}
          {node.kind === "table" && (
            <>
              <ContextMenuItem
                onSelect={() =>
                  openInWorksheet(
                    selectTemplate(node.schema, node.table, catalog),
                  )
                }
              >
                <ExternalLink />
                Query in worksheet
              </ContextMenuItem>
              {!node.view && (
                <>
                  <ContextMenuItem
                    onSelect={() =>
                      openInWorksheet(
                        alterTemplate(node.schema, node.table, catalog),
                      )
                    }
                  >
                    <Pencil />
                    Alter table
                  </ContextMenuItem>
                  <ContextMenuItem onSelect={() => recount(node.table)}>
                    <RefreshCw />
                    Recount rows
                  </ContextMenuItem>
                </>
              )}
              {catalog && (
                <ContextMenuItem onSelect={() => setPermsOpen(true)}>
                  <Shield />
                  Permissions…
                </ContextMenuItem>
              )}
              <ContextMenuSeparator />
              <ContextMenuItem destructive onSelect={() => setDropOpen(true)}>
                <Trash2 />
                {node.view ? "Drop view" : "Drop table"}
              </ContextMenuItem>
            </>
          )}
        </ContextMenuContent>
      </ContextMenu>

      {node.kind === "catalog" && (
        <CreateSchemaDialog
          ws={ws}
          catalog={catalog}
          open={createSchemaOpen}
          onOpenChange={setCreateSchemaOpen}
        />
      )}
      {node.kind === "schema" && (
        <>
          <CreateTableDialog
            ws={ws}
            catalog={catalog}
            schema={node.schema}
            open={createTableOpen}
            onOpenChange={setCreateTableOpen}
          />
          <ConfirmDropDialog
            open={dropOpen}
            onOpenChange={setDropOpen}
            kind="schema"
            name={node.schema}
            pending={dropSchema.isPending}
            onConfirm={async (cascade) => {
              await dropSchema.mutateAsync({ schema: node.schema, cascade });
              toast.success(`Dropped schema ${node.schema}`);
              onDropped?.();
            }}
          />
        </>
      )}
      {node.kind === "table" && (
        <ConfirmDropDialog
          open={dropOpen}
          onOpenChange={setDropOpen}
          kind={node.view ? "view" : "table"}
          name={node.table}
          pending={deleteTable.isPending || deleteView.isPending}
          onConfirm={async () => {
            await (node.view ? deleteView : deleteTable).mutateAsync(
              node.table,
            );
            toast.success(`Dropped ${node.schema}.${node.table}`);
            onDropped?.();
          }}
        />
      )}
      {catalog && node.kind !== "catalog" && (
        <PermissionsDialog
          ws={ws}
          catalog={catalog}
          schema={node.schema}
          table={node.kind === "table" ? node.table : undefined}
          open={permsOpen}
          onOpenChange={setPermsOpen}
        />
      )}
    </>
  );
}
