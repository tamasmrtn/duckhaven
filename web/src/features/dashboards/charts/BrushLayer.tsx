import { useState, type PointerEvent } from "react";
import { cn } from "@/utils";

/** A stretch dragged over a plot, in pixels from its top left corner. */
export interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/**
 * Lies over a plot while its Select button is on, and takes the drag that
 * picks a stretch of it: along x, along y, or a rectangle. A press that does
 * not move picks the point under it. The chart beneath gets no pointer, so a
 * drag neither pans it nor scrolls the page.
 */
export function BrushLayer({
  along,
  onBrush,
}: {
  along?: "x" | "y";
  onBrush: (rect: Rect) => void;
}) {
  const [drag, setDrag] = useState<{
    from: [number, number];
    to: [number, number];
  } | null>(null);
  const at = (e: PointerEvent): [number, number] => {
    const box = e.currentTarget.getBoundingClientRect();
    return [e.clientX - box.left, e.clientY - box.top];
  };
  const rect = drag && {
    left: Math.min(drag.from[0], drag.to[0]),
    top: Math.min(drag.from[1], drag.to[1]),
    right: Math.max(drag.from[0], drag.to[0]),
    bottom: Math.max(drag.from[1], drag.to[1]),
  };
  return (
    <div
      aria-hidden
      data-testid="brush-layer"
      className="absolute inset-0 cursor-crosshair touch-none select-none"
      onPointerDown={(e) => {
        if (e.button > 0) return;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        setDrag({ from: at(e), to: at(e) });
      }}
      onPointerMove={(e) => {
        if (drag) setDrag({ ...drag, to: at(e) });
      }}
      onPointerUp={() => {
        setDrag(null);
        if (rect) onBrush(rect);
      }}
      onPointerCancel={() => setDrag(null)}
    >
      {rect && (
        <div
          className={cn(
            "pointer-events-none absolute border border-[var(--text-tertiary)]/50 bg-[var(--text-tertiary)]/10",
            along === "x" && "border-y-0",
            along === "y" && "border-x-0",
          )}
          style={{
            left: along === "y" ? 0 : rect.left,
            width: along === "y" ? "100%" : rect.right - rect.left,
            top: along === "x" ? 0 : rect.top,
            height: along === "x" ? "100%" : rect.bottom - rect.top,
          }}
        />
      )}
    </div>
  );
}
