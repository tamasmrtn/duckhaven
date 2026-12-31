/**
 * ECharts, with only the parts dashboards draw. Imported lazily by `EChart`, so
 * a page without a chart does not load it.
 */
import {
  LineChart,
  BarChart,
  ScatterChart,
  PieChart,
  FunnelChart,
  GaugeChart,
  RadarChart,
  CustomChart,
  BoxplotChart,
  TreemapChart,
  SunburstChart,
  SankeyChart,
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
import { init, use as register } from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";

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
  CanvasRenderer,
]);

export { init };
