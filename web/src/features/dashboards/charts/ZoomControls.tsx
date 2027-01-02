import {
  useLayoutEffect,
  useRef,
  type ComponentProps,
  type ReactNode,
} from "react";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  RotateCcw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/utils";

/**
 * A button that can be off and still hold the focus: a disabled one drops a
 * keyboard reader back to the top of the page.
 */
function ZoomButton({
  label,
  off,
  onClick,
  className,
  children,
  ...props
}: {
  label?: string;
  off?: boolean;
  onClick: () => void;
  className?: string;
  children: ReactNode;
} & Omit<ComponentProps<typeof Button>, "onClick">) {
  return (
    <Button
      {...props}
      variant="outline"
      size="sm"
      className={cn(
        "h-6 shrink-0 aria-disabled:cursor-default aria-disabled:opacity-50",
        className,
      )}
      aria-label={label}
      title={label}
      aria-disabled={off || undefined}
      onClick={() => !off && onClick()}
    >
      {children}
    </Button>
  );
}

const ICON = "size-3";

/**
 * A long chart's zoom, in its header beside the legend. Zoom in stays at the
 * right end, so the rest appear beside it and not under the pointer.
 */
export function ZoomControls({
  name,
  range,
  finest,
  first,
  last,
  onIn,
  onOut,
  onEarlier,
  onLater,
  onReset,
  panNames = ["Earlier", "Later"],
  vertical,
}: {
  /** The chart's title. */
  name: string;
  /** While zoomed, the stretch in view as words, or "" where it has none. */
  range: string | null;
  /** Nothing is left to zoom in to. */
  finest: boolean;
  /** The view starts at the first point, and ends at the last. */
  first: boolean;
  last: boolean;
  onIn: () => void;
  onOut: () => void;
  onEarlier: () => void;
  onLater: () => void;
  onReset: () => void;
  /** What the two sideways buttons are called. */
  panNames?: [string, string];
  /** Set where the view also pans up and down. */
  vertical?: {
    top: boolean;
    bottom: boolean;
    onUp: () => void;
    onDown: () => void;
  };
}) {
  const zoomed = range !== null;
  const zoomIn = useRef<HTMLButtonElement>(null);
  // Set by a button that may take itself away, so the focus has somewhere to go.
  const leaving = useRef(false);
  useLayoutEffect(() => {
    if (leaving.current && !zoomed) zoomIn.current?.focus();
    leaving.current = false;
  });
  const leave = (act: () => void) => () => {
    leaving.current = true;
    act();
  };

  return (
    <div
      role="group"
      aria-label={`Zoom ${name}`}
      className="flex max-w-full min-w-0 flex-wrap items-center justify-end gap-1 text-2xs text-text-secondary"
    >
      {/* Always there, so its first words are announced. */}
      <span aria-live="polite" className="min-w-0 truncate" title={range ?? ""}>
        {!!range && `Zoomed to ${range}`}
      </span>
      {zoomed && (
        <>
          <ZoomButton
            label={panNames[0]}
            className="w-6 p-0"
            off={first}
            onClick={onEarlier}
          >
            <ChevronLeft className={ICON} aria-hidden />
          </ZoomButton>
          <ZoomButton
            label={panNames[1]}
            className="w-6 p-0"
            off={last}
            onClick={onLater}
          >
            <ChevronRight className={ICON} aria-hidden />
          </ZoomButton>
          {vertical && (
            <>
              <ZoomButton
                label="Pan up"
                className="w-6 p-0"
                off={vertical.top}
                onClick={vertical.onUp}
              >
                <ChevronUp className={ICON} aria-hidden />
              </ZoomButton>
              <ZoomButton
                label="Pan down"
                className="w-6 p-0"
                off={vertical.bottom}
                onClick={vertical.onDown}
              >
                <ChevronDown className={ICON} aria-hidden />
              </ZoomButton>
            </>
          )}
          <ZoomButton className="gap-1 px-2 text-2xs" onClick={leave(onReset)}>
            <RotateCcw className={ICON} aria-hidden />
            Reset zoom
          </ZoomButton>
          <ZoomButton
            label="Zoom out"
            className="w-6 p-0"
            onClick={leave(onOut)}
          >
            <ZoomOut className={ICON} aria-hidden />
          </ZoomButton>
        </>
      )}
      <ZoomButton
        ref={zoomIn}
        label="Zoom in"
        className="w-6 p-0"
        off={finest}
        onClick={onIn}
      >
        <ZoomIn className={ICON} aria-hidden />
      </ZoomButton>
    </div>
  );
}
