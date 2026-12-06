<script setup lang="ts">
import { computed } from 'vue';
import type { EChartsOption } from 'echarts';
import VChart from 'vue-echarts';
import type { Account } from '../../api/types';
import { chartPalette } from '../../charts';
import { useThemeStore } from '../../stores/useThemeStore';

// 额度分布：按"剩余 / 总额"分桶统计账号数，口径与状态页账号表一致。
// 只使用 /api/summary 已返回的真实字段，不生成合成数据。
const props = defineProps<{ accounts: Account[] }>();
const theme = useThemeStore();

const BUCKETS = [
  { name: '≥ 80%', min: 0.8, max: Infinity },
  { name: '50–80%', min: 0.5, max: 0.8 },
  { name: '20–50%', min: 0.2, max: 0.5 },
  { name: '< 20%', min: 0, max: 0.2 },
];

const counts = computed(() => {
  const out = BUCKETS.map(() => 0);
  let unknown = 0;
  for (const a of props.accounts) {
    const q = a.quota;
    if (!q?.known || q.remaining == null || q.total == null || q.total <= 0) {
      unknown += 1;
      continue;
    }
    const ratio = q.remaining / q.total;
    const idx = BUCKETS.findIndex((b) => ratio >= b.min && ratio < b.max);
    if (idx >= 0) out[idx] = (out[idx] ?? 0) + 1;
  }
  return { known: out, unknown };
});

const option = computed<EChartsOption>(() => {
  const p = chartPalette(theme.isDark);
  const labels = [...BUCKETS.map((b) => b.name), '未知'];
  const values = [...counts.value.known, counts.value.unknown];
  return {
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    grid: { left: 44, right: 16, top: 16, bottom: 28 },
    xAxis: {
      type: 'category',
      data: labels,
      axisLabel: { color: p.text, fontSize: 11 },
      axisLine: { lineStyle: { color: p.grid } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      axisLabel: { color: p.text, fontSize: 11 },
      splitLine: { lineStyle: { color: p.grid, type: 'dashed' } },
    },
    series: [
      {
        name: '账号数',
        type: 'bar',
        data: values.map((v, i) => ({
          value: v,
          itemStyle: { color: i === labels.length - 1 ? p.warning : p.brand, borderRadius: [4, 4, 0, 0] },
        })),
        barMaxWidth: 48,
      },
    ],
  };
});
</script>

<template>
  <VChart :option="option" class="chart-box" autoresize />
</template>
