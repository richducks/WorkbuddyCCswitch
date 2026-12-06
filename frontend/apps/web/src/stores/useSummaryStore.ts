import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { apiGet } from '../api/client';
import type { Account, Summary } from '../api/types';

// /api/summary 是全页共享数据（顶栏网关状态 + 状态页账号表 + 权限能力开关）。
// 从模块级 reactive 单例迁移到 Pinia：保留 inflight 合并与 can() 语义，不引入新的请求路径。
export const useSummaryStore = defineStore('summary', () => {
  const summary = ref<Summary | null>(null);
  const loading = ref(false);
  const error = ref('');
  let inflight: Promise<void> | null = null;

  async function load(): Promise<void> {
    loading.value = true;
    error.value = '';
    try {
      summary.value = await apiGet<Summary>('/api/summary');
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err);
    } finally {
      loading.value = false;
      inflight = null;
    }
  }

  function refresh(): Promise<void> {
    // 并发触发（挂载 + 定时 + 手动）合并为一次请求。
    if (!inflight) inflight = load();
    return inflight;
  }

  const gatewayAlive = computed(() => summary.value?.gatewayAlive === true);
  const accounts = computed<Account[]>(() => summary.value?.accounts ?? []);
  const can = (capability: string): boolean => Boolean(summary.value?.permissions?.[capability]);

  return { summary, loading, error, gatewayAlive, accounts, refresh, can };
});
