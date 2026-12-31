import { useEffect, useState } from "react";
import { ApiError } from "@/api/client";
import { dashboardsApi } from "@/api/dashboards";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { useOpenInWorksheet } from "@/features/worksheet/openInWorksheet";
import { cn } from "@/utils";
import type {
  DashboardRunRequest,
  DrillStep,
  RunWidget,
  TableView,
} from "@/types/dashboard";
import type { PreviewTarget } from "../useDashboardRun";
import { TableWidget } from "./TableWidget";
import type { RecordsAsk } from "./WidgetChrome";

/** What the panel's table leaves of the window to its title and its footer. */
const AROUND_PX = 240;

/**
 * The rows behind a mark, in a panel over the dashboard. Each sort, search and
 * page is its own run of the widget, as you, so that it covers every row.
 */
export function RecordsSheet({
  ws,
  target,
  request,
  widget,
  title,
  ask,
  drill,
  openable,
  onClose,
}: {
  ws: string;
  /** The dashboard, by name, or a preview. */
  target: string | PreviewTarget;
  /** The parameters and filters the page shows. */
  request: DashboardRunRequest;
  widget: string;
  title: string;
  ask: RecordsAsk;
  drill?: DrillStep[];
  /** Whether the query stands on its own, without values to bind. */
  openable: boolean;
  onClose: () => void;
}) {
  const [view, setView] = useState<TableView>({});
  const [answer, setAnswer] = useState<{
    event: RunWidget | null;
    error: string | null;
    body: string;
  }>({ event: null, error: null, body: "" });
  const openInWorksheet = useOpenInWorksheet(ws);
  const name = typeof target === "string" ? target : null;
  const preview = typeof target === "string" ? null : target.preview;
  const body = JSON.stringify({
    ...request,
    widgets: [widget],
    list_parameters: false,
    view: {
      [widget]: {
        ...view,
        records: ask.mark,
        ...(drill?.length && { drill }),
      },
    },
  } satisfies DashboardRunRequest);
  const pending = answer.body !== body;

  useEffect(() => {
    const abort = new AbortController();
    const asked = JSON.parse(body) as DashboardRunRequest;
    void (async () => {
      let event: RunWidget | null = null;
      let error: string | null = null;
      try {
        for await (const next of preview
          ? dashboardsApi.runPreview(ws, preview, asked, abort.signal)
          : dashboardsApi.run(ws, name!, asked, abort.signal)) {
          if (next.type === "widget" && next.id === widget) event = next;
          if (next.type === "error") error = next.message;
        }
        if (!event) error ??= "The records could not be read.";
      } catch (err) {
        error =
          err instanceof ApiError
            ? err.message
            : "The records could not be read.";
      }
      if (!abort.signal.aborted) setAnswer({ event, error, body });
    })();
    return () => abort.abort();
  }, [ws, name, preview, widget, body]);

  const { event } = answer;
  const failed =
    answer.error ?? (event && event.state !== "ok" ? event.error : null);
  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent
        className="flex w-full flex-col gap-3 p-4 sm:max-w-3xl"
        // What opened the panel was a menu item, which is gone: the widget's
        // own menu button takes the focus back.
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          document
            .querySelector<HTMLElement>(
              `#widget-${widget} [aria-label^="Actions for"]`,
            )
            ?.focus();
        }}
      >
        <SheetHeader className="space-y-1 pr-6 text-left">
          <SheetTitle className="text-sm">Records behind {title}</SheetTitle>
          <SheetDescription className="text-xs">
            {ask.summary || "Every row this widget reads."}
          </SheetDescription>
        </SheetHeader>
        <div
          aria-busy={pending}
          className={cn("min-h-0", pending && event && "opacity-60")}
        >
          {failed ? (
            <p role="alert" className="text-xs text-text-secondary">
              {failed}
            </p>
          ) : event?.rows ? (
            <TableWidget
              columns={event.rows.columns}
              data={event.rows.data}
              truncated={event.rows.truncated}
              label={`records of ${title}`}
              table={event.table}
              view={view}
              onView={setView}
              height={Math.max(320, window.innerHeight - AROUND_PX)}
            />
          ) : (
            <div className="space-y-2" aria-label="Reading records">
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-3/4" />
            </div>
          )}
        </div>
        {openable && event?.sql && (
          <Button
            variant="outline"
            size="sm"
            className="h-7 self-start text-xs"
            onClick={() =>
              void openInWorksheet({
                sql: event.sql!,
                title: `Records of ${title}`,
              })
            }
          >
            Open in worksheet
          </Button>
        )}
      </SheetContent>
    </Sheet>
  );
}
