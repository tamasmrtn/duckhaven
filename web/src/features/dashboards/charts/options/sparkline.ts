import type { EChartsCoreOption } from "echarts/core";
import type { ChartTheme } from "../theme";
import { base, floating, type Pointed } from "./shapes";

/** A kpi's history: the shape of it, with no axes. */
export function sparklineOption({
  values,
  bars,
  color,
  theme,
  tooltip,
}: {
  values: (number | null)[];
  bars: boolean;
  color: string;
  theme: ChartTheme;
  tooltip: (i: number) => HTMLElement;
}): EChartsCoreOption {
  return {
    ...base(theme),
    grid: { left: 3, right: 3, top: 3, bottom: 3 },
    xAxis: {
      type: "category",
      show: false,
      boundaryGap: bars,
      data: values.map((_, i) => String(i)),
    },
    // A bar's length is its value, so bars keep zero; a line fits its data.
    yAxis: { type: "value", show: false, scale: !bars },
    tooltip: {
      ...floating(true, (p) => tooltip(p.dataIndex)),
      trigger: "axis",
      formatter: (p: Pointed[]) => tooltip(p[0].dataIndex),
    },
    series: [
      bars
        ? {
            id: "history",
            type: "bar",
            data: values,
            itemStyle: { color, borderRadius: [2, 2, 0, 0] },
          }
        : {
            id: "history",
            type: "line",
            data: values,
            showSymbol: false,
            symbolSize: 6,
            lineStyle: { color, width: 2 },
            itemStyle: { color },
          },
    ],
  };
}
