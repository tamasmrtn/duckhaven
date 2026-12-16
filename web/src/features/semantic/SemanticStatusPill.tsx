import { cn } from "@/utils";
import type { ModelStatus, ValidationState } from "@/types/semantic";

const statusStyles: Record<ModelStatus, string> = {
  draft: "bg-[var(--pill-queued)] text-white",
  published: "bg-[var(--pill-success)] text-white",
  deprecated: "bg-[var(--pill-cancelled)] text-white",
};

const statusTitles: Record<"model" | "metric", Record<ModelStatus, string>> = {
  model: {
    draft: "Not yet authoritative — the assistant will not use it.",
    published:
      "Authoritative. The assistant uses its published metrics; each metric is published on its own.",
    deprecated: "Retired. Still readable, but excluded from new answers.",
  },
  metric: {
    draft:
      "Not yet authoritative — the assistant and dashboards will not use it until it is published.",
    published: "Authoritative. The assistant and dashboards can use it.",
    deprecated: "Retired. Still readable, but excluded from new answers.",
  },
};

/**
 * Publishing state, which here is a trust statement rather than decoration:
 * `published` is precisely the boundary at which a definition starts being
 * quoted back to people as what the organization means. A model and each of its
 * metrics carry one of their own, so the tooltip says which it is describing.
 */
export function StatusPill({
  status,
  kind = "model",
}: {
  status: ModelStatus;
  kind?: "model" | "metric";
}) {
  return (
    <span
      title={statusTitles[kind][status]}
      className={cn(
        "inline-flex items-center rounded px-1.5 py-0.5 text-2xs font-medium",
        statusStyles[status],
      )}
    >
      {status}
    </span>
  );
}

const validationStyles: Record<ValidationState, string> = {
  ok: "bg-[var(--status-success)]/15 text-[var(--status-success)]",
  broken: "bg-[var(--status-failed)]/15 text-[var(--status-failed)]",
  unchecked: "bg-[var(--status-queued)]/15 text-text-secondary",
};

const validationLabels: Record<ValidationState, string> = {
  ok: "resolves",
  broken: "broken",
  unchecked: "unchecked",
};

const validationTitles: Record<ValidationState, string> = {
  ok: "Checked against the catalog, and every column it names is still there.",
  broken:
    "This no longer resolves against the catalog. It is withheld from the assistant until it is fixed.",
  // The distinction that matters: not a softer "ok", but "nobody has looked
  // since something changed".
  unchecked: "Not checked since it last changed. Validate to find out.",
};

export function ValidationPill({ state }: { state: ValidationState }) {
  if (state === "ok") return null;
  return (
    <span
      title={validationTitles[state]}
      className={cn(
        "inline-flex items-center rounded px-1.5 py-0.5 text-2xs font-medium",
        validationStyles[state],
      )}
    >
      {validationLabels[state]}
    </span>
  );
}
