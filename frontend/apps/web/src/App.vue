<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute } from 'vue-router';
import StatusPill from './components/StatusPill.vue';
import { naiveTheme, themeOverrides } from './theme';
import { useSummaryStore } from './stores/useSummaryStore';
import { useThemeStore } from './stores/useThemeStore';

const route = useRoute();
const summaryStore = useSummaryStore();
const theme = useThemeStore();
const collapsed = ref(false);
const navOpen = ref(false);

// 顶栏网关状态依赖 /api/summary，由布局层统一拉取；深链进入任一页面都能看到。
onMounted(summaryStore.refresh);

const navGroups = [
  {
    title: '总览',
    items: [
      { to: '/status', label: '状态总览', glyph: '▦' },
      { to: '/usage', label: '用量分析', glyph: '▤' },
    ],
  },
  {
    title: '资源',
    items: [
      { to: '/accounts', label: '账号管理', glyph: '◎' },
      { to: '/providers', label: '供应商', glyph: '◇' },
      { to: '/session', label: '会话管理', glyph: '◷' },
    ],
  },
  {
    title: '运维',
    items: [
      { to: '/checkin', label: '签到管理', glyph: '✓' },
      { to: '/diagnostics', label: '诊断中心', glyph: '⚙' },
      { to: '/settings', label: '设置', glyph: '☰' },
    ],
  },
];

const currentTitle = computed(() => String(route.meta.title ?? '控制台'));

function closeNav(): void {
  navOpen.value = false;
}
</script>

<template>
  <n-config-provider :theme="naiveTheme(theme.isDark)" :theme-overrides="themeOverrides(theme.isDark)">
    <div class="app-shell" :class="{ 'is-collapsed': collapsed, 'is-nav-open': navOpen }">
      <aside class="sidebar">
        <a class="sidebar-brand" href="/v2/" title="控制台首页">
          <span class="sidebar-mark">W</span>
          <span v-if="!collapsed">CC Switch</span>
        </a>
        <nav class="sidebar-nav" aria-label="主导航">
          <template v-for="group in navGroups" :key="group.title">
            <div v-if="!collapsed" class="nav-group-title">{{ group.title }}</div>
            <RouterLink
              v-for="item in group.items"
              :key="item.to"
              :to="item.to"
              class="nav-item"
              :class="{ 'is-active': route.path === item.to }"
              :title="item.label"
              :aria-current="route.path === item.to ? 'page' : undefined"
              @click="closeNav"
            >
              <span class="nav-item-glyph" aria-hidden="true">{{ item.glyph }}</span>
              <span v-if="!collapsed">{{ item.label }}</span>
            </RouterLink>
          </template>
        </nav>
        <div class="sidebar-foot">
          <n-button quaternary size="tiny" block @click="collapsed = !collapsed">
            {{ collapsed ? '展开 »' : '« 收起' }}
          </n-button>
        </div>
      </aside>

      <div class="main-column">
        <header class="topbar">
          <n-button quaternary size="small" class="mobile-nav-btn" aria-label="打开导航" @click="navOpen = !navOpen">☰</n-button>
          <div class="topbar-title">
            {{ currentTitle }}
            <span class="topbar-sub">Hermes 模型接入控制台</span>
          </div>
          <div class="topbar-right">
            <StatusPill :alive="summaryStore.gatewayAlive" :unknown="!summaryStore.summary" />
            <n-tooltip trigger="hover">
              <template #trigger>
                <n-button quaternary size="small" :aria-label="theme.isDark ? '切换浅色主题' : '切换深色主题'" @click="theme.toggle()">
                  {{ theme.isDark ? '浅色' : '深色' }}
                </n-button>
              </template>
              切换主题
            </n-tooltip>
            <a class="tab" href="/logout/">退出</a>
          </div>
        </header>

        <main class="page">
          <n-alert v-if="summaryStore.error" type="error" :closable="false" class="page-error" title="无法读取控制台状态">
            {{ summaryStore.error }}
          </n-alert>
          <RouterView />
        </main>
      </div>
    </div>
  </n-config-provider>
</template>
