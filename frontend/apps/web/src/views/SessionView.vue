<script setup lang="ts">
import { computed, h, ref } from 'vue';
import { NButton, type DataTableColumns } from 'naive-ui';
import PageHeader from '../components/PageHeader.vue';
import { assertOk, cancelSession } from '../api/actions';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const busy = ref(false);
const message = ref('');
const error = ref('');

type SessionRow = Record<string, unknown>;
const sessions = computed<SessionRow[]>(() =>
  (summary.summary?.sessions ?? []).map((item) => (item && typeof item === 'object' ? (item as SessionRow) : {})),
);
const canWrite = computed(() => summary.can('accounts'));

function field(row: SessionRow, ...keys: string[]): string {
  for (const key of keys) {
    const value = row[key];
    if (value != null && value !== '') return String(value);
  }
  return '—';
}

async function cancel(row: SessionRow): Promise<void> {
  const sid = field(row, 'id', 'sid', 'sessionId');
  if (sid === '—') return;
  busy.value = true;
  error.value = '';
  message.value = '';
  try {
    assertOk(await cancelSession({ sessionId: sid }), '取消失败');
    message.value = `已请求取消会话 ${sid}`;
    await summary.refresh();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

const columns: DataTableColumns<SessionRow> = [
  { key: 'id', title: '会话', minWidth: 200, render: (row) => h('code', null, field(row, 'id', 'sid', 'sessionId')) },
  { key: 'label', title: '名称', minWidth: 180, render: (row) => field(row, 'label', 'name', 'model') },
  {
    key: 'state', title: '状态', width: 120,
    render: (row) => h('span', null, field(row, 'state', 'status')),
  },
  { key: 'created', title: '创建时间', minWidth: 180, render: (row) => field(row, 'createdAt', 'created', 'startedAt') },
  {
    key: 'actions', title: '操作', width: 100, fixed: 'right',
    render: (row) => canWrite.value
      ? h(NButton, { size: 'tiny', quaternary: true, type: 'error', disabled: busy.value, onClick: () => cancel(row) }, { default: () => '取消' })
      : h('span', { class: 'cell-sub' }, '只读'),
  },
];

function rowKey(row: SessionRow): string {
  return field(row, 'id', 'sid', 'sessionId');
}
</script>

<template>
  <section class="view">
    <PageHeader title="会话管理" subtitle="查看进行中的网关会话；取消操作由服务端校验权限">
      <template #actions>
        <n-button secondary :loading="summary.loading" @click="summary.refresh()">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="message" type="success" :closable="true" @close="message = ''">{{ message }}</n-alert>
    <n-alert v-if="error" type="error" :closable="true" @close="error = ''">{{ error }}</n-alert>

    <n-card :bordered="false" size="small">
      <n-data-table v-if="sessions.length" size="small" :columns="columns" :data="sessions"
        :row-key="rowKey" :scroll-x="780" :bordered="false" />
      <div v-else class="empty">当前没有进行中的会话。</div>
    </n-card>
  </section>
</template>
