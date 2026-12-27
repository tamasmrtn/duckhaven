import { useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
} from "@/components/ui/command";
import {
  Book,
  Table2,
  Layers,
  Bookmark as SavedQueryIcon,
  LayoutDashboard as DashboardIcon,
  Ruler as ModelIcon,
  Clock,
} from "lucide-react";
import { useWorkspaces } from "@/queries/workspaces";
import { useMe } from "@/queries/auth";
import { useWorkspaceSearch } from "@/queries/search";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { getRecentlyViewed, isRoutableEntry } from "@/utils/recentlyViewed";
import { objectPath } from "@/utils/objectPath";
import { isView } from "@/features/catalog/relation";
import { ViewIcon } from "@/features/catalog/ViewIcon";
import { useOpenInWorksheet } from "@/features/worksheet/openInWorksheet";
import { searchSystemCatalog } from "@/features/catalog/systemSearch";
import { useSystemCatalog } from "@/queries/systemCatalog";
import { navItems } from "./navItems";
import { StorageIcon } from "./StorageIcon";
import type { SearchResult } from "@/types/search";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  currentWs?: string;
}

export function CommandPalette({
  open,
  onClose,
  currentWs,
}: CommandPaletteProps) {
  const navigate = useNavigate();
  const { data: workspaces = [] } = useWorkspaces();
  const { data: me } = useMe();
  const isAdmin = (me?.permissions?.length ?? 0) > 0;

  const openWorksheet = useOpenInWorksheet(currentWs ?? "");
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebouncedValue(query, 200);
  const searching = query.trim().length >= 2;
  const { data: found = [] } = useWorkspaceSearch(
    currentWs ?? "",
    searching ? debouncedQuery : "",
  );
  // The server's search does not cover the `duckhaven` system catalog; its
  // tables are already listed whole, so they are matched here.
  const { data: system } = useSystemCatalog(currentWs ?? "");
  const results = [
    ...found,
    ...(searching ? searchSystemCatalog(system, debouncedQuery) : []),
  ];

  // Reset on close (rather than on open) so this stays a plain event handler
  // instead of a setState-in-effect: every close path — Escape, outside
  // click, or selecting a result via go() below — clears the query, so the
  // next open always starts fresh.
  function close() {
    setQuery("");
    onClose();
  }

  function go(to: string) {
    close();
    void navigate({ to } as Parameters<typeof navigate>[0]);
  }

  function openSavedQuery(r: SearchResult) {
    if (!currentWs || !r.id || r.sql == null) return;
    close();
    void openWorksheet({
      sql: r.sql,
      title: r.name,
      savedQueryId: r.id,
      agentId: r.default_agent_id ?? null,
    });
  }

  const needle = query.trim().toLowerCase();
  const filteredWorkspaces = workspaces.filter(
    (ws) => !needle || ws.name.toLowerCase().includes(needle),
  );
  const filteredNavItems = navItems.filter(
    (item) =>
      (!item.requiresAdmin || isAdmin) &&
      (!needle || item.label.toLowerCase().includes(needle)),
  );

  const catalogResults = results.filter(
    (r): r is SearchResult & { type: "catalog" } => r.type === "catalog",
  );
  const schemaResults = results.filter(
    (r): r is SearchResult & { type: "schema" } => r.type === "schema",
  );
  const relationResults = results.filter(
    (r): r is SearchResult & { type: "table" } => r.type === "table",
  );
  const relationGroups = [
    {
      heading: "Tables",
      kind: "table",
      Icon: Table2,
      items: relationResults.filter((r) => !isView(r)),
    },
    {
      heading: "Views",
      kind: "view",
      Icon: ViewIcon,
      items: relationResults.filter(isView),
    },
  ];
  const savedQueryResults = results.filter((r) => r.type === "saved_query");
  const dashboardResults = results.filter((r) => r.type === "dashboard");
  const modelResults = results.filter((r) => r.type === "semantic_model");
  const recent =
    currentWs && !searching
      ? getRecentlyViewed(currentWs).filter(isRoutableEntry)
      : [];

  return (
    <Dialog open={open} onOpenChange={(v) => !v && close()}>
      <DialogContent
        className="p-0 gap-0 max-w-lg"
        aria-label="Command palette"
      >
        <DialogHeader className="sr-only">
          <DialogTitle>Command palette</DialogTitle>
          <DialogDescription>
            Search commands, workspaces, tables, dashboards and models.
          </DialogDescription>
        </DialogHeader>
        <Command className="rounded-lg" shouldFilter={false}>
          <CommandInput
            value={query}
            onValueChange={setQuery}
            placeholder="Search commands, workspaces, tables…"
            className="h-11"
            autoFocus
          />
          <CommandList className="max-h-[400px]">
            <CommandEmpty>No results found.</CommandEmpty>

            {recent.length > 0 && (
              <CommandGroup heading="Recent">
                {recent.map((r) => (
                  <CommandItem
                    key={`recent-${r.type}-${r.catalog}-${r.schema}-${r.name}`}
                    value={`recent ${r.name}`}
                    onSelect={() =>
                      go(
                        objectPath(currentWs!, {
                          type: r.type,
                          catalog: r.catalog,
                          schema_name: r.schema,
                          name: r.name,
                        }),
                      )
                    }
                    className="gap-2"
                  >
                    <Clock className="size-4 text-text-secondary" />
                    <span className="truncate">{r.name}</span>
                    <span className="ml-auto truncate text-2xs text-text-tertiary">
                      {r.catalog}.{r.schema}
                    </span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {catalogResults.length > 0 && (
              <CommandGroup heading="Catalogs">
                {catalogResults.map((r) => (
                  <CommandItem
                    key={`catalog-${r.name}`}
                    value={`catalog ${r.name}`}
                    onSelect={() => go(objectPath(currentWs!, r))}
                    className="gap-2"
                  >
                    <Book className="size-4 text-text-secondary" />
                    <span className="truncate">{r.name}</span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {schemaResults.length > 0 && (
              <CommandGroup heading="Schemas">
                {schemaResults.map((r) => (
                  <CommandItem
                    key={`schema-${r.catalog}-${r.name}`}
                    value={`schema ${r.name}`}
                    onSelect={() => go(objectPath(currentWs!, r))}
                    className="gap-2"
                  >
                    <Layers className="size-4 text-text-secondary" />
                    <span className="truncate">{r.name}</span>
                    <span className="ml-auto truncate text-2xs text-text-tertiary">
                      {r.catalog}
                    </span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {relationGroups.map(
              ({ heading, kind, Icon, items }) =>
                items.length > 0 && (
                  <CommandGroup key={heading} heading={heading}>
                    {items.map((r) => (
                      <CommandItem
                        key={`${kind}-${r.catalog}-${r.schema_name}-${r.name}`}
                        value={`${kind} ${r.name}`}
                        onSelect={() => go(objectPath(currentWs!, r))}
                        className="gap-2"
                      >
                        <Icon className="size-4 text-text-secondary" />
                        <span className="truncate">{r.name}</span>
                        <span className="ml-auto truncate text-2xs text-text-tertiary">
                          {r.catalog}.{r.schema_name}
                        </span>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                ),
            )}

            {savedQueryResults.length > 0 && (
              <CommandGroup heading="Saved queries">
                {savedQueryResults.map((r) => (
                  <CommandItem
                    key={`saved-query-${r.id}`}
                    value={`saved query ${r.name}`}
                    onSelect={() => openSavedQuery(r)}
                    className="gap-2"
                  >
                    <SavedQueryIcon className="size-4 text-text-secondary" />
                    <span className="truncate">{r.name}</span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {dashboardResults.length > 0 && (
              <CommandGroup heading="Dashboards">
                {dashboardResults.map((r) => (
                  <CommandItem
                    key={`dashboard-${r.name}`}
                    value={`dashboard ${r.name}`}
                    onSelect={() =>
                      go(
                        `/${encodeURIComponent(currentWs!)}/dashboards/${encodeURIComponent(r.name)}`,
                      )
                    }
                    className="gap-2"
                  >
                    <DashboardIcon className="size-4 text-text-secondary" />
                    <span className="truncate">{r.title ?? r.name}</span>
                    <span className="ml-auto truncate text-2xs text-text-tertiary">
                      {r.name}
                    </span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {modelResults.length > 0 && (
              <CommandGroup heading="Semantic models">
                {modelResults.map((r) => (
                  <CommandItem
                    key={`semantic-model-${r.name}`}
                    value={`semantic model ${r.name}`}
                    onSelect={() =>
                      go(
                        `/${encodeURIComponent(currentWs!)}/semantic/${encodeURIComponent(r.name)}`,
                      )
                    }
                    className="gap-2"
                  >
                    <ModelIcon className="size-4 text-text-secondary" />
                    <span className="truncate">{r.title ?? r.name}</span>
                    <span className="ml-auto truncate text-2xs text-text-tertiary">
                      {r.name}
                    </span>
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {filteredWorkspaces.length > 0 && (
              <CommandGroup heading="Workspaces">
                {filteredWorkspaces.map((ws) => (
                  <CommandItem
                    key={ws.id}
                    value={`workspace ${ws.name}`}
                    onSelect={() =>
                      go(`/${encodeURIComponent(ws.slug)}/worksheets`)
                    }
                    className="gap-2"
                  >
                    <StorageIcon
                      kind={ws.storage_backend_kind}
                      className="text-text-secondary"
                    />
                    {ws.name}
                  </CommandItem>
                ))}
              </CommandGroup>
            )}

            {currentWs && filteredNavItems.length > 0 && (
              <>
                <CommandSeparator />
                <CommandGroup heading="Navigate">
                  {filteredNavItems.map((item) => (
                    <CommandItem
                      key={item.segment}
                      value={item.label.toLowerCase()}
                      onSelect={() =>
                        go(`/${encodeURIComponent(currentWs)}/${item.segment}`)
                      }
                      className="gap-2"
                    >
                      <item.icon className="size-4 text-text-secondary" />
                      {item.label}
                    </CommandItem>
                  ))}
                </CommandGroup>
              </>
            )}
          </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
