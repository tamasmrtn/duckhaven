import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { flushSync } from "react-dom";
import type { EChartsCoreOption, EChartsType } from "echarts/core";
import { Button } from "@/components/ui/button";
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
  /** A right-click, or a long press: it asks what to do. */
  menu?: boolean;
}

export interface ChartEvents {
  onClick?: (at: PointerAt, chart: ChartInstance) => void;
  onDown?: (at: PointerAt, chart: ChartInstance) => void;
  onMove?: (at: PointerAt, chart: ChartInstance) => void;
  onUp?: (at: PointerAt, chart: ChartInstance) => void;
  onLeave?: () => void;
  /**
   * A mark was clicked, by its index in its series' data, ahead of the same
   * click's `onClick`.
   */
  onItem?: (dataIndex: number, item: Item) => void;
  /** The reader zoomed or panned by wheel, pinch or drag. */
  onZoom?: (chart: ChartInstance) => void;
}

/** Which mark a click hit, as ECharts names it. */
export interface Item {
  seriesId?: string;
  seriesIndex?: number;
  /** `edge` for a flow between two nodes. */
  dataType?: string;
  /** A Ctrl or Cmd key was held. */
  toggle?: boolean;
  /** A right-click, or a long press: it asks what to do. */
  menu?: boolean;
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

/** How far a finger moves before its direction counts. */
const SWIPE = 4;

/**
 * Keeps from ECharts the gestures that are the page's. It cancels every wheel
 * over a zoomable plot before it looks for Ctrl, and every touch on a zoomed
 * one, so neither could scroll past a chart.
 */
function leaveScrolling(host: HTMLElement): () => void {
  const wheel = (event: Event) => {
    const { ctrlKey, metaKey } = event as WheelEvent;
    if (!ctrlKey && !metaKey) event.stopPropagation();
  };
  let from: Touch | null = null;
  let scrolling = false;
  const start = (event: TouchEvent) => {
    from = event.touches.length === 1 ? event.touches[0] : null;
    scrolling = false;
  };
  const move = (event: TouchEvent) => {
    // Two fingers pinch, which is the chart's.
    if (!from || event.touches.length !== 1) return;
    if (!scrolling) {
      const dx = Math.abs(event.touches[0].clientX - from.clientX);
      const dy = Math.abs(event.touches[0].clientY - from.clientY);
      if (Math.max(dx, dy) < SWIPE) {
        event.stopPropagation();
        return;
      }
      if (dx >= dy) {
        from = null;
        return;
      }
      scrolling = true;
    }
    event.stopPropagation();
  };
  const passive = { capture: true, passive: true };
  host.addEventListener("wheel", wheel, passive);
  host.addEventListener("mousewheel", wheel, passive);
  host.addEventListener("touchstart", start, passive);
  host.addEventListener("touchmove", move, passive);
  return () => {
    host.removeEventListener("wheel", wheel, passive);
    host.removeEventListener("mousewheel", wheel, passive);
    host.removeEventListener("touchstart", start, passive);
    host.removeEventListener("touchmove", move, passive);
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
      // The second is what reaches into a scrolling panel.
      {
        rootMargin: "200px",
        scrollMargin: "200px",
      } as IntersectionObserverInit,
    );
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [ref, seen]);
  return seen;
}

/**
 * One ECharts canvas. It is created when first scrolled near or when the page
 * is printed, updated in place when `option` changes, and resized with its box.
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
  const [failed, setFailed] = useState(false);
  // A chart that was never scrolled near still has to be on paper.
  const [printing, setPrinting] = useState(false);
  const drawn = seen || printing;
  // Read at call time, so a handler never has to be bound again.
  const handlers = useRef(events);
  const ready = useRef(onReady);
  const latest = useRef(option);
  // Before anything can reach the chart: an effect put off until after paint
  // leaves the last render's handlers answering what this one shows.
  useLayoutEffect(() => {
    handlers.current = events;
    ready.current = onReady;
    latest.current = option;
  });

  // Fetched by a chart that exists, seen or not, so printing need not wait.
  useEffect(() => {
    if (engine) return;
    loadEngine().then(setEngine, () => setFailed(true));
  }, [engine]);

  useEffect(() => {
    const print = () =>
      // Drawn before the page is captured, which is as soon as this returns.
      flushSync(() => {
        setPrinting(true);
        setEngine(loadedEngine());
      });
    window.addEventListener("beforeprint", print);
    return () => window.removeEventListener("beforeprint", print);
  }, []);

  useEffect(() => {
    if (!engine || !drawn || !host.current) return;
    const instance = engine.init(host.current, null, { renderer: "canvas" });
    instance.setOption(latest.current);
    const restore = leaveScrolling(host.current);
    const zr = instance.getZr();
    // The tooltip hangs from the page, so a scroll would leave it behind.
    let pointing = false;
    const point = () => (pointing = true);
    const scrolled = () => {
      if (!pointing) return;
      pointing = false;
      instance.dispatchAction({ type: "hideTip" });
    };
    const anywhere = { capture: true, passive: true };
    document.addEventListener("scroll", scrolled, anywhere);
    zr.on("click", (e) => handlers.current?.onClick?.(pointer(e), instance));
    zr.on("contextmenu", (e) =>
      handlers.current?.onClick?.({ ...pointer(e), menu: true }, instance),
    );
    zr.on("mousedown", (e) => {
      point();
      // A right button asks a question; it starts no drag.
      if ((e.event as unknown as MouseEvent | undefined)?.button === 2) return;
      handlers.current?.onDown?.(pointer(e), instance);
    });
    zr.on("mousemove", (e) => {
      point();
      handlers.current?.onMove?.(pointer(e), instance);
    });
    zr.on("mouseup", (e) => handlers.current?.onUp?.(pointer(e), instance));
    zr.on("globalout", () => handlers.current?.onLeave?.());
    instance.on("datazoom", () => handlers.current?.onZoom?.(instance));
    const item = (menu: boolean) => (p: unknown) => {
      const {
        dataIndex,
        seriesId,
        seriesIndex,
        dataType,
        event: at,
      } = p as Item & { dataIndex: number; event?: PointerEventLike };
      handlers.current?.onItem?.(dataIndex, {
        seriesId,
        seriesIndex,
        dataType,
        toggle: !!(at?.event?.ctrlKey || at?.event?.metaKey),
        ...(menu && { menu }),
      });
    };
    instance.on("click", item(false));
    instance.on("contextmenu", item(true));
    const resize = new ResizeObserver(() => instance.resize());
    resize.observe(host.current);
    setChart(instance);
    ready.current?.(instance);
    return () => {
      resize.disconnect();
      restore();
      document.removeEventListener("scroll", scrolled, anywhere);
      ready.current?.(null);
      instance.dispose();
      setChart(null);
    };
  }, [engine, drawn]);

  useEffect(() => {
    // Series are replaced whole, so one that is gone leaves. The rest merges:
    // replacing the grid or an axis would cut off a pan in progress.
    chart?.setOption(option, { replaceMerge: ["series"] });
  }, [chart, option]);

  if (failed && !engine) {
    return (
      <div
        role="status"
        className={cn(
          "flex h-full w-full flex-col items-center justify-center gap-2 text-center text-xs text-text-secondary",
          className,
        )}
        style={style}
      >
        <p>This chart could not be loaded.</p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => window.location.reload()}
        >
          Reload page
        </Button>
      </div>
    );
  }
  return (
    <div ref={host} className={cn("h-full w-full", className)} style={style} />
  );
}
