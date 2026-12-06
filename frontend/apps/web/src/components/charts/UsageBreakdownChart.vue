<script setup lang="ts">
import { computed } from 'vue';
import type { EChartsOption } from 'echarts';
import VChart from 'vue-echarts';
import type { UsageKpi } from '../../api/types';
import { chartPalette } from '../../charts';
import { useThemeStore } from '../../stores/useThemeStore';
import { fmtInt } from '../../format';

// 请求构成：按 KPI 中真实的 codex / gateway 请求数拆分，剩余归入"其他"。
// 不生成趋势假数据——后端未提供按日序列前，只展示可核验的构成。
const props = defineProps<{ kpi: UsageKpi }>();
const theme = useThemeStore();

const parts = computed(() => {
  const total = Math.max(0, Number(props.kpi.requests) || 0);
  const codex = Math.max(0, Number(props.kpi.codex_requests) || 0);
  const gateway = Math.max(0, Number(props.kpi.gateway_requests) || 0);
  const known = codex + gateway;
  const other = Math.max(0, total - known);
  return [
    { name: 'CC Switch', value: codex, color: 'brand' as const },
    { name: 'WorkBuddy 网关', value: gateway, color: 'success' as const },
    { name: '其他', value: other, color: 'warning' as const },
  ];
});

const option = computed<EChartsOption>(() => {
  const p = chartPalette(theme.isDark);
  return {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      valueFormatter: (v: unknown) => `${fmtInt(Number(v) || 0)} 次`,
    },
    grid: { left: 110, right: 24, top: 12, bottom: 28 },
    xAxis: {
      type: 'value',
      axisLabel: { color: p.text, fontSize: 11, formatter: (v: number) => fmtInt(v) },
      splitLine: { lineStyle: { color: p.grid, type: 'dashed' } },
    },
    yAxis: {
      type: 'category',
      data: parts.value.map((item) => item.name),
      axisLabel: { color: p.text, fontSize: 11 },
      axisLine: { lineStyle: { color: p.grid } },
      axisTick: { show: false },
    },
    series: [
      {
        name: '请求数',
        type: 'bar',
        data: parts.value.map((item) => ({
          value: item.value,
          itemStyle: { color: p[item.color], borderRadius: [0, 4, 4, 0] },
        })),
        barMaxWidth: 28,
        label: { show: true, position: 'right', color: p.text, formatter: ({ value }) => fmtInt(Number(value) || 0) },
      },
    ],
  };
});
</script>

<template>
  <VChart :option="option" class="chart-box" autoresize />
</template>
