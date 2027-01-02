import { SquareDashedMousePointer } from "lucide-react";
import { Button } from "@/components/ui/button";

/** Turns a chart's drag from panning or zooming into selecting. */
export function BrushButton({
  on,
  onToggle,
}: {
  on: boolean;
  onToggle: () => void;
}) {
  return (
    <Button
      variant={on ? "default" : "outline"}
      size="sm"
      className="size-6 p-0"
      aria-label="Select by dragging"
      title="Select by dragging"
      aria-pressed={on}
      onClick={onToggle}
    >
      <SquareDashedMousePointer className="size-3" aria-hidden />
    </Button>
  );
}
