<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import PageHeader from '../components/PageHeader.vue';
import KpiCard from '../components/KpiCard.vue';
import { getDiagnostics, getHermesConfig } from '../api/actions';
import type { DiagnosticsSnapshot } from '../api/types';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const media = ref<DiagnosticsSnapshot | null>(null);
const hasApiKey = ref<boolean | null>(null);
const loading = ref(false);
const error = ref('');

// 诊断页只展示状态与字段名，绝不回显 apiKey / Token / Cookie 的值。
const hermesReady = computed(() => (hasApiKey.value === null ? '—' : hasApiKey.value ? '已配置' : '未配置'));

async function load(): Promise<void> {
  loading.value = true;
  error.value = '';
  try {
    const results = await Promise.allSettled([getDiagnostics(), getHermesConfig()]);
    const mediaResult = results[0];
    const hermesResult = results[1];
    media.value = mediaResult.status === 'fulfilled' ? mediaResult.value : null;
    if (hermesResult.status === 'fulfilled') {
      const value = hermesResult.value;
      hasApiKey.value = typeof value?.apiKey === 'string' && value.apiKey.length > 0;
    } else {
      hasApiKey.value = null;
    }
    const failed = results.filter((r) => r.status === 'rejected');
    if (failed.length) {
      error.value = failed
        .map((r) => (r.status === 'rejected' && r.reason instanceof Error ? r.reason.message : '未知错误'))
        .join('；');
    }
  } finally {
    loading.value = false;
  }
}

function safeText(value: unknown): string {
  if (value == null || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

onMounted(load);
</script>

<template>
  <section class="view">
    <PageHeader title="诊断中心" subtitle="网关、桥接、媒体与 Hermes 配置摘要（敏感值不回显）">
      <template #actions>
        <n-button secondary :loading="loading" @click="load">重新检测</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="error" type="warning" :closable="true" @close="error = ''">部分检测失败：{{ error }}</n-alert>

    <div class="kpis">
      <KpiCard :value="summary.summary?.gatewayAlive ? '运行中' : '离线'" label="网关状态" />
      <KpiCard :value="summary.summary?.bridgePort ?? '—'" label="桥接端口" />
      <KpiCard :value="hermesReady" label="Hermes 配置" />
      <KpiCard :value="summary.summary?.version ?? '—'" label="网关版本" />
    </div>

    <n-card :bordered="false" size="small" title="连接摘要">
      <dl class="acct-card-body">
        <dt>桥接地址</dt><dd>{{ summary.summary?.bridgeUrl || '—' }}</dd>
        <dt>快照时间</dt><dd>{{ summary.summary?.now || '—' }}</dd>
        <dt>会话数</dt><dd>{{ summary.summary?.sessions?.length ?? '—' }}</dd>
      </dl>
    </n-card>

    <n-card :bordered="false" size="small" title="媒体服务">
      <div v-if="loading && !media" class="empty"><n-spin size="large" /></div>
      <template v-else>
        <n-alert v-if="!media" type="info" :closable="false">暂无媒体服务状态。</n-alert>
        <dl v-else class="acct-card-body">
          <dt>状态</dt><dd>{{ safeText(media.status ?? media.state ?? media.ok) }}</dd>
          <dt>字段</dt><dd>{{ Object.keys(media).join('、') || '—' }}</dd>
        </dl>
      </template>
    </n-card>

    <n-alert type="info" :closable="false">
      出于安全考虑，密钥、Cookie、令牌与授权码只以「已配置 / 未配置」展示，不会在控制台中回显明文。
    </n-alert>
  </section>
</template>
