/**
 * A stand-in for ECharts: jsdom has no canvas. Each chart records the option
 * it was given and the handlers bound to it, so a test reads what would be
 * drawn and plays a pointer over it. `svgOf` draws an option for real, with
 * ECharts' server-side SVG, where a test is about the picture itself.
 *
 * Pixels stand for data here: a pointer at `offsetX: 3` is on the point at
 * index 3 of a category axis, or at the value 3 of a number axis.
 */
import {
  BarChart,
  BoxplotChart,
  CustomChart,
  SankeyChart,
  SunburstChart,
  TreemapChart,
  FunnelChart,
  GaugeChart,
  LineChart,
  PieChart,
  RadarChart,
  ScatterChart,
} from "echarts/charts";
import {
  CalendarComponent,
  DataZoomInsideComponent,
  GridComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  RadarComponent,
  TooltipComponent,
} from "echarts/components";
import { init, setPlatformAPI, use as register } from "echarts/core";
import { SVGRenderer } from "echarts/renderers";
import { act } from "@testing-library/react";
import { vi } from "vitest";

register([
  LineChart,
  BarChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  DataZoomInsideComponent,
  MarkLineComponent,
  MarkAreaComponent,
  MarkPointComponent,
  PieChart,
  FunnelChart,
  GaugeChart,
  RadarChart,
  CustomChart,
  RadarComponent,
  BoxplotChart,
  TreemapChart,
  SunburstChart,
  SankeyChart,
  CalendarComponent,
  SVGRenderer,
]);

// ECharts measures text on a canvas, which jsdom lacks; an estimate does.
setPlatformAPI({
  measureText: (text) => ({ width: (text?.length ?? 0) * 6 }),
});

export type Option = any;

type Handler = (event: unknown) => void;

export class FakeChart {
  option: Option = {};
  disposed = false;
  host: HTMLElement;
  private zr = new Map<string, Handler>();
  private own = new Map<string, Handler>();
  constructor(host: HTMLElement) {
    this.host = host;
  }
  /** A whole option replaces the last; a partial one merges, series by id. */
  setOption(option: Option, how?: { replaceMerge?: string[] }) {
    if (how?.replaceMerge || !this.option.series) {
      this.option = option;
      return;
    }
    this.option = {
      ...this.option,
      tooltip: { ...this.option.tooltip, ...option.tooltip },
      series: this.option.series.map((held: Option) => ({
        ...held,
        ...option.series?.find((s: Option) => s.id === held.id),
      })),
    };
  }
  getOption() {
    return this.option;
  }
  on(name: string, handler: Handler) {
    this.own.set(name, handler);
  }
  getZr() {
    return {
      on: (name: string, handler: Handler) => this.zr.set(name, handler),
      setCursorStyle: () => undefined,
    };
  }
  dispatchAction = vi.fn();
  convertFromPixel(_: unknown, point: number[]) {
    return point;
  }
  convertToPixel(_: unknown, value: number | number[]): any {
    return Array.isArray(value) ? value.map((v) => v * 10) : value * 10;
  }
  containPixel() {
    return true;
  }
  getWidth() {
    return 400;
  }
  resize() {}
  dispose() {
    this.disposed = true;
  }

  /** A pointer event on the plot. */
  pointer(
    name:
      | "click"
      | "contextmenu"
      | "mousedown"
      | "mousemove"
      | "mouseup"
      | "globalout",
    offsetX = 0,
    offsetY = 0,
    event: Record<string, unknown> = {},
  ) {
    act(() =>
      this.zr.get(name)?.({
        offsetX,
        offsetY,
        event: { type: name, ...event },
      }),
    );
  }
  /** A click on a mark, by its index in its series' data. */
  clickItem(dataIndex: number, more: Record<string, unknown> = {}) {
    act(() => this.own.get("click")?.({ dataIndex, ...more }));
  }
  /**
   * A click on the plot at `offsetX`, on a mark where one is given, in the
   * order ECharts raises it: the pointer's event first, then the mark's.
   */
  async click(
    offsetX = 0,
    offsetY = 0,
    event: Record<string, unknown> = {},
    mark?: Record<string, unknown>,
  ) {
    await act(async () => {
      this.zr.get("click")?.({
        offsetX,
        offsetY,
        event: { type: "click", ...event },
      });
      if (mark) this.own.get("click")?.(mark);
    });
  }
  /** A right-click on a mark at `offsetX`, in the same order. */
  askItem(dataIndex: number, offsetX = dataIndex, mark: object = {}) {
    act(() => {
      this.zr.get("contextmenu")?.({
        offsetX,
        offsetY: 0,
        event: { type: "contextmenu" },
      });
      this.own.get("contextmenu")?.({ dataIndex, ...mark });
    });
  }
  /** A wheel, pinch or drag that left this stretch in view. */
  zoomedTo(startValue: number, endValue: number) {
    this.option = { ...this.option, dataZoom: [{ startValue, endValue }] };
    act(() => this.own.get("datazoom")?.({}));
  }
  /** Drags from one point to another. */
  drag(from: number, to: number) {
    this.pointer("mousedown", from);
    this.pointer("mousemove", to);
    this.pointer("mouseup", to);
  }
  /** The series of one id, or every one of a type. */
  series(id: string): Option {
    return this.option.series.find((s: Option) => s.id === id);
  }
  lines(): Option[] {
    return this.option.series.filter((s: Option) => s.type === "line");
  }
  bars(): Option[] {
    return this.option.series.filter((s: Option) => s.type === "bar");
  }
  /** The tooltip as it shows over one value of the position axis. */
  tooltip(axisValue: string | number): HTMLElement {
    return this.option.tooltip.formatter([{ axisValue }]);
  }
}

export const created: FakeChart[] = [];

export const fakeEngine = {
  init: (host: HTMLElement) => {
    const chart = new FakeChart(host);
    created.push(chart);
    return chart;
  },
};

/** The charts drawn inside `element`, in reading order. */
export function chartsIn(element: Element): FakeChart[] {
  return created.filter((c) => !c.disposed && element.contains(c.host));
}

export function chartIn(element: Element): FakeChart {
  const [chart] = chartsIn(element);
  if (!chart) throw new Error("No chart is drawn there.");
  return chart;
}

/** `option` as ECharts draws it. */
export function svgOf(
  option: Option,
  width = 400,
  height = 224,
): SVGSVGElement {
  const chart = init(null, null, {
    renderer: "svg",
    ssr: true,
    width,
    height,
  });
  chart.setOption(option);
  const text = chart.renderToSVGString();
  chart.dispose();
  return new DOMParser().parseFromString(text, "image/svg+xml")
    .documentElement as unknown as SVGSVGElement;
}

/** The labels an axis draws: those under the plot, or those left of it. */
export function axisLabels(option: Option, side: "bottom" | "left"): string[] {
  const height = 224;
  const svg = svgOf(option, 400, height);
  const { left, bottom } = option.grid;
  return [...svg.querySelectorAll("text")]
    .map((node) => {
      const at = /translate\(([-\d.]+)[ ,]([-\d.]+)\)/.exec(
        node.getAttribute("transform") ?? "",
      );
      return {
        text: node.textContent ?? "",
        x: Number(at?.[1] ?? node.getAttribute("x") ?? 0),
        y: Number(at?.[2] ?? node.getAttribute("y") ?? 0),
      };
    })
    .filter((t) =>
      side === "bottom"
        ? t.y > height - bottom
        : t.x < left && t.y <= height - bottom + 6,
    )
    .sort((a, b) => (side === "bottom" ? a.x - b.x : b.y - a.y))
    .map((t) => t.text);
}
