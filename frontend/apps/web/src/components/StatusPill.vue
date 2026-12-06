<script setup lang="ts">
import { computed } from 'vue';

// 顶栏网关状态胶囊：data-testid 与旧 PoC 一致，E2E 无需修改。
const props = defineProps<{ alive: boolean; unknown?: boolean }>();

const cssClass = computed(() =>
  props.unknown ? 'pill pill--muted' : props.alive ? 'pill pill--ok' : 'pill pill--bad',
);
const text = computed(() => (props.unknown ? '网关 —' : props.alive ? '网关运行中' : '网关离线'));
</script>

<template>
  <span :class="cssClass" data-testid="gateway-pill">{{ text }}</span>
</template>
