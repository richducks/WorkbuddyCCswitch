<script setup lang="ts">
// 统一页面标题区，所有视图共用，避免各页重复布局 markup。
defineProps<{ title: string; subtitle?: string }>();
</script>

<template>
  <div class="view-head">
    <div>
      <h1 class="view-title">{{ title }}</h1>
      <p v-if="subtitle" class="view-sub">{{ subtitle }}</p>
    </div>
    <slot name="actions" />
  </div>
</template>
