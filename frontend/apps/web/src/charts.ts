// ECharts 按需注册：只打包实际使用的图表与组件，避免引入完整 echarts 包。
import { use } from 'echarts/core';
import { BarChart, LineChart, PieChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TitleComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';

use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TitleComponent,
  TooltipComponent,
  CanvasRenderer,
]);

// 图表配色取自 Design Token，深浅主题共用同一组语义色。
export function chartPalette(isDark: boolean) {
  return {
    brand: isDark ? '#58a6ff' : '#0969da',
    success: isDark ? '#3fb950' : '#1a7f37',
    warning: isDark ? '#d29922' : '#9a6700',
    danger: isDark ? '#f85149' : '#cf222e',
    text: isDark ? '#9ea7b3' : '#59636e',
    grid: isDark ? '#30363d' : '#d0d7de',
    surface: isDark ? '#161b22' : '#ffffff',
  };
}
