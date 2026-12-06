import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { apiGet, apiPost } from '../api/client';
import type { UsageKpi, UsageRefreshResult, UsageSnapshotDoc } from '../api/types';
import { fmtInt } from '../format';
import { useSummaryStore } from './useSummaryStore';

export type NoticeType = 'info' | 'success' | 'error' | 'warning';

export const useUsageStore = defineStore('usage', () => {
  const summary = useSummaryStore();
  const doc = ref<UsageSnapshotDoc | null>(null);
  const loading = ref(false);
  const refreshing = ref(false);
  const notice = ref('');
  const noticeType = ref<NoticeType>('info');

  const kpi = computed<UsageKpi | null>(() =>
    doc.value?.available && doc.value.payload?.kpi?.requests ? doc.value.payload.kpi : null,
  );
  const hasUsd = computed(() => (kpi.value?.codex_requests ?? 0) > 0 || kpi.value?.cost != null);
  const hasCredits = computed(() => (kpi.value?.gateway_requests ?? 0) > 0 || kpi.value?.credit != null);
  const emptyHint = computed(() =>
    !doc.value ? '' : doc.value.available ? '暂无用量记录。通过网关发出请求后，可回来刷新查看。' : doc.value.hint || '尚未生成用量数据。',
  );
  // 刷新是写操作：前端按能力隐藏入口，服务端独立校验 RBAC。
  const canRefresh = computed(() => summary.can('usage_refresh'));

  function announce(message: string, type: NoticeType = 'info'): void {
    notice.value = message;
    noticeType.value = type;
  }

  function apply(next: UsageSnapshotDoc): void {
    doc.value = next;
  }

  async function load(): Promise<void> {
    loading.value = true;
    try {
      apply(await apiGet<UsageSnapshotDoc>('/api/usage'));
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
      apply(result.snapshot ?? { available: false, hint: '刷新完成，但没有生成用量快照。' });
      const s = result.summary;
      const added = (s?.new_rows ?? 0) + (s?.gateway_new_rows ?? 0);
      announce(`已刷新 · 新增 ${fmtInt(added)} 条 · 共 ${fmtInt(s?.total_requests)} 次请求`, 'success');
    } catch (err) {
      announce(
        `刷新未完成：${err instanceof Error ? err.message : String(err)}${kpi.value ? ' 仍显示上一次数据。' : ''}`,
        'error',
      );
    } finally {
      refreshing.value = false;
    }
  }

  return {
    doc,
    loading,
    refreshing,
    notice,
    noticeType,
    kpi,
    hasUsd,
    hasCredits,
    emptyHint,
    canRefresh,
    announce,
    load,
    refresh,
  };
});
