import { computed, reactive } from 'vue';
import { apiGet } from '../api/client';
import type { Summary } from '../api/types';

// /api/summary 是全页共享数据（顶栏网关状态 + 状态页账号表 + 权限能力开关），
// PoC 阶段用模块级单例代替 Pinia：跨页状态变多再按规划引入 Pinia。
interface SummaryState {
  summary: Summary | null;
  loading: boolean;
  error: string;
}

const state = reactive<SummaryState>({ summary: null, loading: false, error: '' });
let inflight: Promise<void> | null = null;

async function load(): Promise<void> {
  state.loading = true;
  state.error = '';
  try {
    state.summary = await apiGet<Summary>('/api/summary');
  } catch (err) {
    state.error = err instanceof Error ? err.message : String(err);
  } finally {
    state.loading = false;
    inflight = null;
  }
}

export function useSummary() {
  function refresh(): Promise<void> {
    // 并发触发（挂载 + 定时 + 手动）合并为一次请求。
    if (!inflight) inflight = load();
    return inflight;
  }
  const gatewayAlive = computed(() => state.summary?.gatewayAlive === true);
  const can = (capability: string): boolean => Boolean(state.summary?.permissions?.[capability]);
  return { state, refresh, gatewayAlive, can };
}
