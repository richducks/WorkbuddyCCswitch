<script setup lang="ts">
import { onMounted } from 'vue';
import { useRoute } from 'vue-router';
import { useSummary } from './composables/useSummary';

const route = useRoute();
// 顶栏网关状态依赖 /api/summary，由布局层统一拉取；深链进入任一页面都能看到。
const { state, refresh, gatewayAlive } = useSummary();
onMounted(refresh);

// 顶栏导航只含 PoC 两页；用量页对只读角色仍可读（刷新按钮在页内按权限隐藏）。
const nav = [
  { to: '/status', label: '状态' },
  { to: '/usage', label: '用量' },
];
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <a class="brand" href="/v2/">Hermes <span class="brand-sub">模型接入</span>控制台</a>
      <nav class="tabs" aria-label="主导航">
        <RouterLink
          v-for="item in nav"
          :key="item.to"
          :to="item.to"
          class="tab"
          :class="{ 'tab--active': route.path === item.to }"
          :aria-current="route.path === item.to ? 'page' : undefined"
        >
          {{ item.label }}
        </RouterLink>
      </nav>
      <div class="topbar-right">
        <span v-if="state.summary" class="pill" :class="gatewayAlive ? 'pill--ok' : 'pill--bad'" data-testid="gateway-pill">
          网关{{ gatewayAlive ? '运行中' : '离线' }}
        </span>
        <span v-else class="pill pill--muted" data-testid="gateway-pill">网关 —</span>
        <a class="tab" href="/logout/">退出</a>
      </div>
    </header>
    <main class="page">
      <t-alert v-if="state.error" theme="error" message="无法读取控制台状态" :close="false" class="page-error">
        {{ state.error }}
      </t-alert>
      <RouterView />
    </main>
  </div>
</template>
