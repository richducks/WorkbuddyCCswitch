<script setup lang="ts">
import { computed, h, onMounted, ref, watch } from 'vue';
import { NButton, NTag, type DataTableColumns } from 'naive-ui';
import PageHeader from '../components/PageHeader.vue';
import KpiCard from '../components/KpiCard.vue';
import { assertOk, checkinAll, manualCheckin, saveCheckinSettings } from '../api/actions';
import type { ActionResult, Account } from '../api/types';
import { fmtClock } from '../format';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const busy = ref(false);
const message = ref('');
const error = ref('');
const autoEnabled = ref(false);

watch(() => summary.summary?.autoCheckinEnabled, (value) => { autoEnabled.value = value === true; }, { immediate: true });

const canCheckin = computed(() => summary.can('checkin'));
const canSettings = computed(() => summary.can('checkin_settings'));
const accounts = computed<Account[]>(() => summary.accounts);
const successCount = computed(() => accounts.value.filter((a) => a.checkin.status === 'success').length);

async function run(action: () => Promise<ActionResult>, okText: string): Promise<void> {
  busy.value = true;
  error.value = '';
  message.value = '';
  try {
    assertOk(await action(), okText);
    message.value = okText;
    await summary.refresh();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

async function toggleAuto(value: boolean): Promise<void> {
  await run(() => saveCheckinSettings({ enabled: value }), value ? '已开启自动签到' : '已关闭自动签到');
  autoEnabled.value = value;
}

function checkinType(a: Account): 'success' | 'error' | 'warning' | 'default' {
  const s = a.checkin.status;
  if (s === 'success') return 'success';
  if (s === 'failed' || s === 'missed') return 'error';
  if (s) return 'warning';
  return 'default';
}

const columns: DataTableColumns<Account> = [
  {
    key: 'label', title: '账号', minWidth: 180,
    render: (a) => h('div', { class: 'acct-name' }, [
      h('span', { class: 'acct-label' }, a.label),
      a.checkinOnly ? h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => '仅签到' }) : null,
    ]),
  },
  {
    key: 'status', title: '今日状态', width: 150,
    render: (a) => h(NTag, { size: 'small', bordered: false, type: checkinType(a) }, { default: () => a.checkin.label }),
  },
  { key: 'attempts', title: '尝试', width: 80, render: (a) => String(a.checkin.attempts ?? '—') },
  { key: 'next', title: '下次', minWidth: 160, render: (a) => (a.checkin.nextAt ? fmtClock(a.checkin.nextAt) : '—') },
  {
    key: 'actions', title: '操作', width: 100, fixed: 'right',
    render: (a) => canCheckin.value
      ? h(NButton, {
          size: 'tiny', quaternary: true, disabled: busy.value,
          onClick: () => run(() => manualCheckin({ file: a.file }), `已触发「${a.label}」签到`),
        }, { default: () => '签到' })
      : h('span', { class: 'cell-sub' }, '只读'),
  },
];

onMounted(summary.refresh);
</script>

<template>
  <section class="view">
    <PageHeader title="签到管理" subtitle="今日签到状态、手动补签与自动签到设置">
      <template #actions>
        <n-button v-if="canCheckin" type="primary" :loading="busy" @click="run(() => checkinAll({}), '已触发全部签到')">全部签到</n-button>
        <n-button secondary :loading="summary.loading" @click="summary.refresh()">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="message" type="success" :closable="true" @close="message = ''">{{ message }}</n-alert>
    <n-alert v-if="error" type="error" :closable="true" @close="error = ''">{{ error }}</n-alert>

    <div class="kpis">
      <KpiCard :value="accounts.length" label="账号总数" />
      <KpiCard :value="successCount" label="今日签到成功" />
      <KpiCard :value="`${successCount} / ${accounts.length}`" label="完成度" />
    </div>

    <n-card :bordered="false" size="small">
      <template #header>
        <div class="panel-head">
          <span>自动签到</span>
          <n-switch v-model:value="autoEnabled" :disabled="!canSettings || busy" @update:value="toggleAuto" />
        </div>
      </template>
      <p class="cell-sub">关闭后仅保留手动签到；服务端按账号独立校验权限与状态。</p>
    </n-card>

    <n-card :bordered="false" size="small">
      <n-data-table v-if="accounts.length" size="small" :columns="columns" :data="accounts"
        :row-key="(row: Account) => row.file" :scroll-x="720" :bordered="false" />
      <div v-else class="empty">尚无账号。</div>
    </n-card>
  </section>
</template>
