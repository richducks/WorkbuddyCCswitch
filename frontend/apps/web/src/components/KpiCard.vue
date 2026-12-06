<script setup lang="ts">
// KPI 卡片：数值、标签与可选分母，统一 tabular-nums 与 hover 反馈。
defineProps<{ value: string | number; label: string; denominator?: string }>();
</script>

<template>
  <div class="kpi">
    <div class="kpi-v">
      {{ value }}
      <span v-if="denominator" class="kpi-den">{{ denominator }}</span>
    </div>
    <div class="kpi-k">{{ label }}</div>
  </div>
</template>
