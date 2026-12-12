/** Swap: ECharts is the current renderer. The spec and option builder stay. */

import * as echarts from "echarts/core";
import { BarChart, FunnelChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";

echarts.use([
  BarChart,
  LineChart,
  ScatterChart,
  HeatmapChart,
  FunnelChart,
  GridComponent,
  TooltipComponent,
  VisualMapComponent,
  SVGRenderer,
]);

export function mountChart(el: HTMLElement, option: Record<string, unknown>): () => void {
  const chart = echarts.init(el, undefined, { renderer: "svg", useDirtyRect: false });
  chart.setOption(option, true);
  const onResize = () => chart.resize();
  window.addEventListener("resize", onResize);
  return () => {
    window.removeEventListener("resize", onResize);
    chart.dispose();
  };
}
