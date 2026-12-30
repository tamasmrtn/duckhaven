import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { EChartsCoreOption, EChartsType } from "echarts/core";
import { cn } from "@/utils";
import { loadedEngine, loadEngine } from "./loadEngine";

export type ChartInstance = EChartsType;

/** A pointer on the plot, in pixels from the chart's top left corner. */
export interface PointerAt {
  offsetX: number;
  offsetY: number;
  /** A Ctrl or Cmd key was held. */
  toggle: boolean;
  touch: boolean;
}

export interface ChartEvents {
  onClick?: (at: PointerAt, chart: ChartInstance) => void;
  onDown?: (at: PointerAt, chart: ChartInstance) => void;
  onMove?: (at: PointerAt, chart: ChartInstance) => void;
  onUp?: (at: PointerAt, chart: ChartInstance) => void;
  onLeave?: () => void;
  /** The reader zoomed or panned by wheel, pinch or drag. */
  onZoom?: (chart: ChartInstance) => void;
}

interface PointerEventLike {
  offsetX: number;
  offsetY: number;
  event?: Event & {
    ctrlKey?: boolean;
    metaKey?: boolean;
    pointerType?: string;
  };
}

function pointer(e: PointerEventLike): PointerAt {
  const raw = e.event;
  return {
    offsetX: e.offsetX,
    offsetY: e.offsetY,
    toggle: !!(raw?.ctrlKey || raw?.metaKey),
    touch: raw?.pointerType === "touch" || !!raw?.type.startsWith("touch"),
  };
}

/** True once the element has come near the screen, and from then on. */
function useSeen(ref: React.RefObject<HTMLElement | null>): boolean {
  const [seen, setSeen] = useState(
    () => typeof IntersectionObserver === "undefined",
  );
  useEffect(() => {
    if (seen || !ref.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setSeen(true);
      },
      { rootMargin: "200px" },
    );
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [ref, seen]);
  return seen;
}

/**
 * One ECharts canvas. It is created when first scrolled near, updated in place
 * when `option` changes, and resized with its box.
 *
 * The canvas is a picture: whoever draws with this gives it a text
 * alternative.
 */
export function EChart({
  option,
  events,
  onReady,
  className,
  style,
}: {
  option: EChartsCoreOption;
  events?: ChartEvents;
  /** The chart, once it exists, and null once it is gone. */
  onReady?: (chart: ChartInstance | null) => void;
  className?: string;
  style?: CSSProperties;
}) {
  const host = useRef<HTMLDivElement>(null);
  const seen = useSeen(host);
  const [engine, setEngine] = useState(loadedEngine);
  const [chart, setChart] = useState<ChartInstance | null>(null);
  // Read at call time, so a handler never has to be bound again.
  const handlers = useRef(events);
  const ready = useRef(onReady);
  useEffect(() => {
    handlers.current = events;
    ready.current = onReady;
  });

  useEffect(() => {
    if (!engine && seen) void loadEngine().then(setEngine);
  }, [engine, seen]);

  useEffect(() => {
    if (!engine || !seen || !host.current) return;
    const instance = engine.init(host.current, null, { renderer: "canvas" });
    const zr = instance.getZr();
    zr.on("click", (e) => handlers.current?.onClick?.(pointer(e), instance));
    zr.on("mousedown", (e) => handlers.current?.onDown?.(pointer(e), instance));
    zr.on("mousemove", (e) => handlers.current?.onMove?.(pointer(e), instance));
    zr.on("mouseup", (e) => handlers.current?.onUp?.(pointer(e), instance));
    zr.on("globalout", () => handlers.current?.onLeave?.());
    instance.on("datazoom", () => handlers.current?.onZoom?.(instance));
    const resize = new ResizeObserver(() => instance.resize());
    resize.observe(host.current);
    setChart(instance);
    ready.current?.(instance);
    return () => {
      resize.disconnect();
      ready.current?.(null);
      instance.dispose();
      setChart(null);
    };
  }, [engine, seen]);

  useEffect(() => {
    // Series are replaced whole, so one that is gone leaves. The rest merges:
    // replacing the grid or an axis would cut off a pan in progress.
    chart?.setOption(option, { replaceMerge: ["series"] });
  }, [chart, option]);

  return (
    <div ref={host} className={cn("h-full w-full", className)} style={style} />
  );
}
