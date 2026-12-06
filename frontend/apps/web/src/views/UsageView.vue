<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { apiGet, apiPost } from '../api/client';
import type { UsageKpi, UsageRefreshResult, UsageSnapshotDoc } from '../api/types';
import { useSummary } from '../composables/useSummary';
import { fmtCredit, fmtInt, fmtMoney } from '../format';

const { can } = useSummary();
// 刷新会触发 ETL，属写操作：按 /api/summary 注入的 capabilities 隐藏入口；服务端同样校验（只读角色直接 POST 得 403）。
const canRefresh = computed(() => can('usage_refresh'));

const doc = ref<UsageSnapshotDoc | null>(null);
const loading = ref(false);
const refreshing = ref(false);
const notice = ref('');
const noticeTheme = ref<'info' | 'success' | 'error'>('info');
const dashSrc = ref('');
const dashKey = ref(0);

const kpi = computed<UsageKpi | null>(() => (doc.value?.available && doc.value.payload?.kpi?.requests ? doc.value.payload.kpi : null));
const hasUsd = computed(() => ((kpi.value?.codex_requests ?? 0) > 0 || kpi.value?.cost != null));
const hasCredits = computed(() => ((kpi.value?.gateway_requests ?? 0) > 0 || kpi.value?.credit != null));
const emptyHint = computed(() => {
  if (!doc.value) return '';
  return doc.value.available ? '暂无用量记录。通过网关发出请求后，可回来刷新查看。' : doc.value.hint || '尚未生成用量数据。';
});

function announce(message: string, theme: 'info' | 'success' | 'error' = 'info'): void {
  notice.value = message;
  noticeTheme.value = theme;
}

function apply(next: UsageSnapshotDoc, forceDash: boolean): void {
  doc.value = next;
  if (kpi.value) {
    if (forceDash || !dashSrc.value) {
      dashSrc.value = '/usage/dashboard';
      dashKey.value += 1;
    }
  } else {
    dashSrc.value = '';
  }
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    apply(await apiGet<UsageSnapshotDoc>('/api/usage'), false);
  } catch (err) {
    announce(`无法读取用量：${err instanceof Error ? err.message : String(err)}`, 'error');
  } finally {
    loading.value = false;
  }
}

async function refresh(): Promise<void> {
  if (refreshing.value || !canRefresh.value) return;
  refreshing.value = true;
  announce('正在统计用量…');
  try {
    const result = await apiPost<UsageRefreshResult>('/api/usage/refresh', {});
    if (!result.ok) throw new Error(result.error || '没有生成新的用量数据');
    apply(result.snapshot ?? { available: false, hint: '刷新完成，但没有生成用量快照。' }, true);
    const s = result.summary;
    const added = (s?.new_rows ?? 0) + (s?.gateway_new_rows ?? 0);
    announce(`已刷新 · 新增 ${fmtInt(added)} 条 · 共 ${fmtInt(s?.total_requests)} 次请求`, 'success');
  } catch (err) {
    announce(`刷新未完成：${err instanceof Error ? err.message : String(err)}${kpi.value ? ' 仍显示上一次数据。' : ''}`, 'error');
  } finally {
    refreshing.value = false;
  }
}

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

onMounted(load);
</script>

<template>
  <section class="view" data-testid="view-usage">
    <div class="view-head">
      <div>
        <h1 class="view-title">用量总览</h1>
        <p class="view-sub">{{ kpi?.max_dt ? `截至 ${kpi.max_dt}` : '与完整看板共用同一份快照' }}</p>
      </div>
      <t-button v-if="canRefresh" theme="primary" :loading="refreshing" :disabled="refreshing" @click="refresh()">
        {{ refreshing ? '统计中…' : '刷新数据' }}
      </t-button>
    </div>

    <t-alert v-if="notice" :theme="noticeTheme" :message="notice" :close="false" class="status-banner" role="status" />

    <t-loading :loading="loading" show-overlay>
      <template v-if="kpi">
        <div class="kpis">
          <div class="kpi">
            <div class="kpi-v">{{ fmtInt(kpi.requests) }}</div>
            <div class="kpi-k">请求次数</div>
          </div>
          <div v-if="hasCredits" class="kpi">
            <div class="kpi-v">{{ fmtCredit(kpi.credit) }}</div>
            <div class="kpi-k">WorkBuddy 网关消耗</div>
          </div>
          <div v-if="hasUsd" class="kpi">
            <div class="kpi-v">{{ fmtMoney(kpi.cost) }}</div>
            <div class="kpi-k">CC Switch 成本</div>
          </div>
          <div v-if="kpi.cache_rate != null" class="kpi">
            <div class="kpi-v">{{ kpi.cache_rate }}%</div>
            <div class="kpi-k">缓存命中率</div>
          </div>
        </div>
        <p class="usage-footnote">{{ kpi.range }}（北京时间）· 上次统计：{{ doc?.payload?.generated ?? '—' }}</p>
        <t-card class="panel" :bordered="false" header-bordered>
          <template #header>
            <div class="panel-head">
              <span>完整交互看板</span>
              <a class="panel-link" href="/usage/dashboard" target="_blank" rel="noopener">全屏 ↗</a>
            </div>
          </template>
          <div class="usage-dash">
            <iframe :key="dashKey" :src="dashSrc" title="完整交互看板" class="dash-frame" @load="fitDash"></iframe>
          </div>
        </t-card>
      </template>
      <t-alert v-else-if="!loading" theme="info" :message="emptyHint" :close="false" class="status-banner" />
    </t-loading>
  </section>
</template>
