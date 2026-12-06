<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import PageHeader from '../components/PageHeader.vue';
import { assertOk, setLabels, setOrder, setReserve, setReserveAll } from '../api/actions';
import type { ActionResult, Account } from '../api/types';
import { fmtQuota } from '../format';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const busy = ref(false);
const message = ref('');
const error = ref('');
const globalFloor = ref<number | null>(null);
const globalTrigger = ref<number | null>(null);
const selectedFile = ref('');
const oneFloor = ref<number | null>(null);
const oneTrigger = ref<number | null>(null);
const labelText = ref('');
const order = ref<string[]>([]);

const accounts = computed<Account[]>(() => summary.accounts);
const canWrite = computed(() => summary.can('accounts'));
const selectedAccount = computed(() => accounts.value.find((a) => a.file === selectedFile.value) ?? null);
const accountOptions = computed(() =>
  accounts.value.map((a) => ({ label: a.label, value: a.file })),
);

async function run(action: () => Promise<ActionResult>, okText: string): Promise<void> {
  busy.value = true;
  error.value = '';
  message.value = '';
  try {
    const result = await action();
    assertOk(result, okText);
    message.value = okText;
    await summary.refresh();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

function saveGlobal(): void {
  if (globalFloor.value == null) return;
  const payload: Record<string, unknown> = { floor: globalFloor.value };
  if (globalTrigger.value != null) payload.trigger = globalTrigger.value;
  void run(() => setReserveAll(payload), '已更新全部账号保留线');
}

function saveOne(): void {
  const file = selectedFile.value;
  if (!file || oneFloor.value == null) return;
  const payload: Record<string, unknown> = { file, floor: oneFloor.value };
  if (oneTrigger.value != null) payload.trigger = oneTrigger.value;
  void run(() => setReserve(payload), '已更新该账号保留线');
}

function saveLabel(): void {
  if (!selectedFile.value) return;
  void run(() => setLabels({ file: selectedFile.value, label: labelText.value }), '标签已更新');
}

function move(index: number, offset: number): void {
  const next = [...order.value];
  const target = index + offset;
  if (target < 0 || target >= next.length) return;
  const current = next[index];
  const other = next[target];
  if (current === undefined || other === undefined) return;
  next[index] = other;
  next[target] = current;
  order.value = next;
}

function saveOrder(): void {
  void run(() => setOrder({ files: order.value }), '账号顺序已保存');
}

onMounted(() => {
  summary.refresh().then(() => {
    order.value = accounts.value.map((a) => a.file);
  });
});
</script>

<template>
  <section class="view">
    <PageHeader title="设置" subtitle="保留线、标签与账号顺序；所有修改由服务端校验权限">
      <template #actions>
        <n-button secondary :loading="summary.loading" @click="summary.refresh()">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="message" type="success" :closable="true" @close="message = ''">{{ message }}</n-alert>
    <n-alert v-if="error" type="error" :closable="true" @close="error = ''">{{ error }}</n-alert>
    <n-alert v-if="!canWrite" type="info" :closable="false">当前角色为只读，无法保存设置。</n-alert>

    <n-card :bordered="false" size="small" title="全局保留线">
      <div class="toolbar">
        <n-input-number v-model:value="globalFloor" :min="0" placeholder="最低保留积分" :disabled="!canWrite" />
        <n-input-number v-model:value="globalTrigger" :min="0" placeholder="触发消耗值（可选）" :disabled="!canWrite" />
        <n-button type="primary" :disabled="!canWrite || globalFloor == null" :loading="busy" @click="saveGlobal">应用到全部</n-button>
      </div>
    </n-card>

    <n-card :bordered="false" size="small" title="单账号设置">
      <div class="toolbar">
        <n-select v-model:value="selectedFile" :options="accountOptions" placeholder="选择账号" style="min-width: 220px" />
        <n-input-number v-model:value="oneFloor" :min="0" placeholder="最低保留积分" :disabled="!canWrite" />
        <n-input-number v-model:value="oneTrigger" :min="0" placeholder="触发消耗值（可选）" :disabled="!canWrite" />
        <n-button secondary :disabled="!canWrite || !selectedFile || oneFloor == null" :loading="busy" @click="saveOne">保存保留线</n-button>
      </div>
      <div class="toolbar" style="margin-top: 12px">
        <n-input v-model:value="labelText" placeholder="账号标签" :disabled="!canWrite" style="max-width: 260px" />
        <n-button secondary :disabled="!canWrite || !selectedFile" :loading="busy" @click="saveLabel">保存标签</n-button>
        <span v-if="selectedAccount" class="panel-sub">当前：{{ selectedAccount.label }} · 剩余 {{ fmtQuota(selectedAccount.quota?.remaining ?? 0) }}</span>
      </div>
    </n-card>

    <n-card :bordered="false" size="small" title="账号顺序">
      <template #header-extra>
        <n-button size="small" secondary :disabled="!canWrite || busy" @click="saveOrder">保存顺序</n-button>
      </template>
      <ol class="order-list">
        <li v-for="(file, index) in order" :key="file">
          <span>{{ accounts.find((a) => a.file === file)?.label ?? file }}</span>
          <n-space size="small">
            <n-button size="tiny" quaternary :disabled="!canWrite || index === 0" @click="move(index, -1)">上移</n-button>
            <n-button size="tiny" quaternary :disabled="!canWrite || index === order.length - 1" @click="move(index, 1)">下移</n-button>
          </n-space>
        </li>
      </ol>
      <p v-if="!order.length" class="empty">尚无账号。</p>
    </n-card>
  </section>
</template>

<style scoped>
.order-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.order-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-sm);
  background: var(--wb-bg-elevated);
}
</style>
