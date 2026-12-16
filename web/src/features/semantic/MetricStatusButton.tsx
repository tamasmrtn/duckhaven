import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Banner } from "@/components/ui/banner";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ApiError } from "@/api/client";
import { useUpdateMetric } from "@/queries/semantic.mutations";
import type { ModelStatus } from "@/types/semantic";

/**
 * Publish a metric, or take it back to draft.
 *
 * Publishing a model leaves its metrics as they are, so this is the only way a
 * hand-written metric reaches the assistant and dashboards. Publishing needs no
 * confirm: it adds to what people can see. Going back to draft removes it from
 * the assistant and from every dashboard that reads it, so that one asks first.
 *
 * The server refuses to draft a metric a published dashboard reads (409
 * `breaking_dashboards`) and names the dashboards in its message. That message
 * is shown as sent, for the same reason the delete dialog shows its own: it is
 * the list of what has to change first, which this component cannot know.
 */
export function MetricStatusButton({
  ws,
  slug,
  name,
  status,
  modelStatus,
}: {
  ws: string;
  slug: string;
  name: string;
  status: ModelStatus;
  modelStatus: ModelStatus;
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const update = useUpdateMetric(ws, slug);

  // A deprecated metric is retired, not a choice between the other two.
  if (status === "deprecated") return null;

  const publish = () =>
    update.mutate(
      { name, patch: { status: "published" } },
      {
        onSuccess: () =>
          toast.success(
            modelStatus === "published"
              ? `Published ${name}. The assistant and dashboards can use it.`
              : `Published ${name}. The assistant will use it once the model is published.`,
          ),
        onError: (err) =>
          toast.error(
            err instanceof Error ? err.message : `Could not publish ${name}.`,
          ),
      },
    );

  const unpublish = () => {
    setError(null);
    update.mutate(
      { name, patch: { status: "draft" } },
      {
        onSuccess: () => {
          setOpen(false);
          toast.success(`${name} is a draft again.`);
        },
        onError: (err) =>
          setError(
            err instanceof ApiError || err instanceof Error
              ? err.message
              : `Could not take ${name} back to draft.`,
          ),
      },
    );
  };

  if (status === "draft") {
    return (
      <Button
        variant="outline"
        size="sm"
        className="h-7 text-xs"
        aria-label={`Publish metric ${name}`}
        disabled={update.isPending}
        onClick={publish}
      >
        Publish
      </Button>
    );
  }

  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        className="h-7 text-xs text-text-secondary"
        aria-label={`Take metric ${name} back to draft`}
        onClick={() => {
          setError(null);
          setOpen(true);
        }}
      >
        Back to draft
      </Button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Take metric back to draft?</DialogTitle>
            <DialogDescription>
              <code className="font-mono">{name}</code> stops being available to
              the assistant and to dashboards until it is published again.
            </DialogDescription>
          </DialogHeader>

          {error && <Banner>{error}</Banner>}

          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button onClick={unpublish} disabled={update.isPending}>
              {update.isPending ? "Saving…" : "Back to draft"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
