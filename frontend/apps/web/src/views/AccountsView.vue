<script setup lang="ts">
import { computed, h, onMounted, ref } from 'vue';
import { NButton, NSpace, NTag, type DataTableColumns } from 'naive-ui';
import PageHeader from '../components/PageHeader.vue';
import { addAccount, assertOk, manualCheckin, moveAccount, promoteAccount, removeAccount, setLabels, setPins } from '../api/actions';
import type { ActionResult, Account } from '../api/types';
import { fmtClock, fmtQuota } from '../format';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const keyword = ref('');
const statusFilter = ref<'all' | 'active' | 'error' | 'checkinOnly'>('all');
const busy = ref(false);
const message = ref('');
const error = ref('');
const target = ref<Account | null>(null);
const removing = ref(false);
const labeling = ref(false);
const labelText = ref('');
const adding = ref(false);
const addFile = ref('');

const canWrite = computed(() => summary.can('accounts'));
const accounts = computed<Account[]>(() => summary.accounts);
const rows = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  return accounts.value.filter((a) => {
    if (statusFilter.value === 'active' && a.state !== 'active') return false;
    if (statusFilter.value === 'error' && a.state !== 'error') return false;
    if (statusFilter.value === 'checkinOnly' && !a.checkinOnly) return false;
    return !q || `${a.label} ${a.nickname ?? ''} ${a.file}`.toLowerCase().includes(q);
  });
});

function quotaLabel(a: Account): string {
  const q = a.quota;
  return q?.known ? `${fmtQuota(q.remaining)} / ${fmtQuota(q.total)}` : '未知';
}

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

function doCheckin(a: Account): void { void run(() => manualCheckin({ file: a.file }), `已触发「${a.label}」签到`); }
function doPromote(a: Account): void { void run(() => promoteAccount({ file: a.file }), `已升级「${a.label}」`); }
function doMove(a: Account): void { void run(() => moveAccount({ file: a.file, checkinOnly: true }), `已移至签到池「${a.label}」`); }
function doPin(a: Account): void {
  void run(() => setPins({ file: a.file, pinned: !(a.pinRank > 0) }), a.pinRank > 0 ? '已取消置顶' : '已置顶');
}
function openRemove(a: Account): void { target.value = a; removing.value = true; }
function confirmRemove(): void {
  const a = target.value;
  if (!a) return;
  removing.value = false;
  void run(() => removeAccount({ file: a.file }), `已移除「${a.label}」`);
  target.value = null;
}
function openLabel(a: Account): void { target.value = a; labelText.value = a.label ?? ''; labeling.value = true; }
function confirmLabel(): void {
  const a = target.value;
  if (!a) return;
  labeling.value = false;
  void run(() => setLabels({ file: a.file, label: labelText.value }), '标签已更新');
  target.value = null;
}
function confirmAdd(): void {
  adding.value = false;
  void run(() => addAccount(addFile.value ? { file: addFile.value } : {}), '账号已添加');
  addFile.value = '';
}

const columns: DataTableColumns<Account> = [
  {
    key: 'label', title: '账号', minWidth: 180,
    render: (a) => h('div', { class: 'acct-name' }, [
      a.pinRank > 0 ? h(NTag, { size: 'small', bordered: false }, { default: () => '置顶' }) : null,
      h('span', { class: 'acct-label' }, a.label),
      a.nickname ? h(NTag, { size: 'small', bordered: false, class: 'acct-nick' }, { default: () => a.nickname ?? '' }) : null,
      a.checkinOnly ? h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => '仅签到' }) : null,
    ]),
  },
  {
    key: 'state', title: '状态', width: 120,
    render: (a) => h(NTag, {
      size: 'small', bordered: false,
      type: a.state === 'active' ? 'success' : a.state === 'error' ? 'error' : 'default',
    }, { default: () => a.state || '—' }),
  },
  { key: 'quota', title: '额度', minWidth: 180, render: (a) => h('span', { class: 'quota-num' }, quotaLabel(a)) },
  {
    key: 'checkin', title: '签到', width: 140,
    render: (a) => h('div', null, [
      h('span', null, a.checkin.label),
      a.checkin.nextAt ? h('div', { class: 'cell-sub' }, `下次 ${fmtClock(a.checkin.nextAt)}`) : null,
    ]),
  },
  {
    key: 'actions', title: '操作', width: 280, fixed: 'right',
    render: (a) => canWrite.value
      ? h(NSpace, { size: 'small' }, { default: () => [
          h(NButton, { size: 'tiny', quaternary: true, disabled: busy.value, onClick: () => doCheckin(a) }, { default: () => '签到' }),
          h(NButton, { size: 'tiny', quaternary: true, disabled: busy.value, onClick: () => doPin(a) }, { default: () => (a.pinRank > 0 ? '取消置顶' : '置顶') }),
          h(NButton, { size: 'tiny', quaternary: true, disabled: busy.value, onClick: () => openLabel(a) }, { default: () => '标签' }),
          h(NButton, { size: 'tiny', quaternary: true, disabled: busy.value, onClick: () => (a.checkinOnly ? doPromote(a) : doMove(a)) }, { default: () => (a.checkinOnly ? '升级' : '移至签到池') }),
          h(NButton, { size: 'tiny', quaternary: true, type: 'error', disabled: busy.value, onClick: () => openRemove(a) }, { default: () => '移除' }),
        ] })
      : h('span', { class: 'cell-sub' }, '只读'),
  },
];

onMounted(summary.refresh);
</script>

<template>
  <section class="view">
    <PageHeader title="账号管理" subtitle="查看账号池状态，执行置顶、池间移动、升级、签到与移除操作">
      <template #actions>
        <n-button v-if="canWrite" type="primary" :loading="busy" @click="adding = true">添加账号</n-button>
        <n-button secondary :loading="summary.loading" @click="summary.refresh()">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="message" type="success" :closable="true" @close="message = ''">{{ message }}</n-alert>
    <n-alert v-if="error" type="error" :closable="true" @close="error = ''">{{ error }}</n-alert>

    <n-card :bordered="false" size="small">
      <div class="toolbar">
        <n-input v-model:value="keyword" placeholder="搜索账号 / 昵称 / 文件" clearable size="small" style="max-width: 260px" />
        <n-select v-model:value="statusFilter" size="small" style="max-width: 160px"
          :options="[
            { label: '全部', value: 'all' }, { label: '可调度', value: 'active' },
            { label: '异常', value: 'error' }, { label: '仅签到', value: 'checkinOnly' },
          ]" />
        <span class="toolbar-spacer" />
        <span class="panel-sub">共 {{ rows.length }} / {{ accounts.length }} 个</span>
      </div>
      <n-data-table v-if="rows.length" size="small" class="acct-table" :columns="columns" :data="rows"
        :row-key="(row: Account) => row.file" :scroll-x="1080" :bordered="false" />
      <div v-else class="empty">没有符合条件的账号。</div>
    </n-card>

    <n-modal v-model:show="removing" preset="card" title="确认移除账号" size="small" style="max-width: 440px">
      <p>将从账号池移除「{{ target?.label }}」。该操作不可撤销。</p>
      <template #footer>
        <n-space justify="end">
          <n-button size="small" @click="removing = false">取消</n-button>
          <n-button size="small" type="error" @click="confirmRemove">确认移除</n-button>
        </n-space>
      </template>
    </n-modal>

    <n-modal v-model:show="labeling" preset="card" title="编辑标签" size="small" style="max-width: 440px">
      <n-input v-model:value="labelText" placeholder="账号标签" />
      <template #footer>
        <n-space justify="end">
          <n-button size="small" @click="labeling = false">取消</n-button>
          <n-button size="small" type="primary" :disabled="!labelText" @click="confirmLabel">保存</n-button>
        </n-space>
      </template>
    </n-modal>

    <n-modal v-model:show="adding" preset="card" title="添加账号" size="small" style="max-width: 440px">
      <n-input v-model:value="addFile" placeholder="账号文件名（留空由服务端自动选择）" />
      <template #footer>
        <n-space justify="end">
          <n-button size="small" @click="adding = false">取消</n-button>
          <n-button size="small" type="primary" :loading="busy" @click="confirmAdd">添加</n-button>
        </n-space>
      </template>
    </n-modal>
  </section>
</template>
