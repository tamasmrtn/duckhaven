import { useEffect, useRef, useState } from "react";
import { Check, Copy, TriangleAlert } from "lucide-react";
import { cn } from "@/utils";

const RESET_AFTER_MS = 2000;

/** Copies `text` to the clipboard and says whether it worked, aloud as well as by
 * icon: a screen reader hears the outcome from a status that stays mounted, so the
 * change is announced. Where the browser will not give a page the clipboard (an
 * insecure origin, a denied permission) it says so instead of looking like it
 * copied: the icon turns into a red warning for a moment, and a labelled button
 * swaps its words. */
export function CopyButton({
  text,
  label,
  showLabel = false,
  className,
}: {
  text: string;
  /** What the button's accessible name says it copies, e.g. "Copy code". */
  label: string;
  /** Write the name beside the icon, for a button that should not be mistaken
   * for the icon-only one beside it. */
  showLabel?: boolean;
  className?: string;
}) {
  const [outcome, setOutcome] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setOutcome("copied");
    } catch {
      setOutcome("failed");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setOutcome("idle"), RESET_AFTER_MS);
  };

  const words =
    outcome === "copied"
      ? "Copied"
      : outcome === "failed"
        ? "Couldn't copy"
        : label;
  const Icon =
    outcome === "copied" ? Check : outcome === "failed" ? TriangleAlert : Copy;

  return (
    <>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label={showLabel ? undefined : label}
        title={words}
        className={cn(
          // 24px square at least: the smallest target WCAG 2.5.8 allows.
          "inline-flex h-6 min-w-6 items-center justify-center gap-1 rounded px-1 text-text-secondary hover:bg-[var(--bg-elevated)] hover:text-text-primary focus-visible:ring-1 focus-visible:ring-[var(--brand-slate-blue)]",
          showLabel && "px-1.5 text-xs",
          outcome === "failed" &&
            "text-[var(--status-failed)] hover:text-[var(--status-failed)]",
          className,
        )}
      >
        <Icon className="size-3.5" aria-hidden="true" />
        {showLabel && <span>{words}</span>}
      </button>
      <span role="status" className="sr-only">
        {outcome === "idle" ? "" : words}
      </span>
    </>
  );
}
