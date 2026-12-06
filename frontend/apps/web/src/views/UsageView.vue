<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import KpiCard from '../components/KpiCard.vue';
import PageHeader from '../components/PageHeader.vue';
import UsageBreakdownChart from '../components/charts/UsageBreakdownChart.vue';
import { fmtCredit, fmtInt, fmtMoney } from '../format';
import { useUsageStore } from '../stores/useUsageStore';

const usage = useUsageStore();
const dashSrc = ref('');
const dashKey = ref(0);

const kpi = computed(() => usage.kpi);

// 看板 iframe 与本页共用同一份快照（ETL 写出的 usage_dashboard.html），按内容自适应高度，避免页中页滚动条。
function fitDash(event: Event): void {
  const frame = event.target as HTMLIFrameElement | null;
  if (!frame) return;
  let body: HTMLElement | null = null;
  try {
    body = frame.contentDocument?.body ?? null;
  } catch {
    return;
  }
  if (!body) return;
  const fit = () => {
    const docEl = frame.contentDocument?.documentElement;
    const h = Math.max(body?.scrollHeight ?? 0, docEl?.scrollHeight ?? 0);
    frame.style.height = `${Math.max(420, h)}px`;
  };
  fit();
  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(fit);
    ro.observe(body);
    frame.addEventListener('load', () => ro.disconnect(), { once: true });
  }
}

// 每次快照变化（首次加载或手动刷新）都重载看板 iframe，确保 ETL 新写出的 HTML 立即生效。
watch(
  () => usage.doc,
  (next) => {
    if (next?.available && next.payload?.kpi?.requests) {
      dashKey.value += 1;
      dashSrc.value = '/usage/dashboard';
    } else {
      dashSrc.value = '';
    }
  },
  { immediate: true },
);

onMounted(usage.load);
</script>

<template>
  <section class="view" data-testid="view-usage">
    <PageHeader :title="'用量总览'" :subtitle="kpi?.max_dt ? `截至 ${kpi.max_dt}` : '与完整看板共用同一份快照'">
      <template #actions>
        <n-button v-if="usage.canRefresh" type="primary" :loading="usage.refreshing" :disabled="usage.refreshing" @click="usage.refresh()">
          {{ usage.refreshing ? '统计中…' : '刷新数据' }}
        </n-button>
      </template>
    </PageHeader>

    <n-alert v-if="usage.notice" :type="usage.noticeType" :closable="false" class="status-banner" role="status">
      {{ usage.notice }}
    </n-alert>

    <div v-if="usage.loading && !usage.doc" class="empty"><n-spin size="large" /></div>
    <template v-else>
      <template v-if="kpi">
        <div class="kpis">
          <KpiCard :value="fmtInt(kpi.requests)" label="请求次数" />
          <KpiCard v-if="usage.hasCredits" :value="fmtCredit(kpi.credit)" label="WorkBuddy 网关消耗" />
          <KpiCard v-if="usage.hasUsd" :value="fmtMoney(kpi.cost)" label="CC Switch 成本" />
          <KpiCard v-if="kpi.cache_rate != null" :value="`${kpi.cache_rate}%`" label="缓存命中率" />
        </div>
        <p class="usage-footnote">{{ kpi.range }}（北京时间）· 上次统计：{{ usage.doc?.payload?.generated ?? '—' }}</p>

        <n-card class="panel" :bordered="false" title="请求构成" size="small">
          <UsageBreakdownChart :kpi="kpi" />
        </n-card>

        <n-card class="panel" :bordered="false" size="small">
          <template #header>
            <div class="panel-head">
              <span>完整交互看板</span>
              <a class="panel-link" href="/usage/dashboard" target="_blank" rel="noopener">全屏 ↗</a>
            </div>
          </template>
          <div class="usage-dash">
            <iframe :key="dashKey" :src="dashSrc" title="完整交互看板" class="dash-frame" @load="fitDash"></iframe>
          </div>
        </n-card>
      </template>
      <n-alert v-else-if="!usage.loading" type="info" :closable="false" class="status-banner">
        {{ usage.emptyHint }}
      </n-alert>
    </template>
  </section>
</template>
