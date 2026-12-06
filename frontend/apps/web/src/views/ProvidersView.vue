<script setup lang="ts">
import { computed, h, onMounted, ref } from 'vue';
import { NButton, NSpace, type DataTableColumns } from 'naive-ui';
import PageHeader from '../components/PageHeader.vue';
import { addProvider, assertOk, editProvider, listProviders, removeProvider } from '../api/actions';
import type { Provider } from '../api/types';
import { useSummaryStore } from '../stores/useSummaryStore';

const summary = useSummaryStore();
const rows = ref<Provider[]>([]);
const loading = ref(false);
const busy = ref(false);
const message = ref('');
const error = ref('');
const showForm = ref(false);
const editing = ref<string | null>(null);
const removing = ref<Provider | null>(null);
const form = ref({ id: '', name: '', url: '', transport: 'chat_completions', defaultModel: '', models: '', keyEnv: '' });

const canWrite = computed(() => summary.can('providers'));

function modelsText(row: Provider): string {
  return Array.isArray(row.models) ? row.models.filter((v): v is string => typeof v === 'string').join('\n') : '';
}

function copyCommand(row: Provider): void {
  const command = typeof row.command === 'string' ? row.command : '';
  if (!command) return;
  if (!navigator.clipboard) { error.value = '当前环境不支持剪贴板，请手动选择命令文本'; return; }
  void navigator.clipboard.writeText(command).then(
    () => { message.value = '配置命令已复制'; error.value = ''; },
    () => { error.value = '剪贴板不可用，请手动选择命令文本'; },
  );
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = '';
  try {
    const result = await listProviders();
    rows.value = Array.isArray(result.providers) ? result.providers : Array.isArray(result.items) ? result.items : [];
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

function openCreate(): void {
  editing.value = null;
  form.value = { id: '', name: '', url: '', transport: 'chat_completions', defaultModel: '', models: '', keyEnv: '' };
  showForm.value = true;
}

function openEdit(row: Provider): void {
  editing.value = typeof row.id === 'string' ? row.id : null;
  const defaultModel = typeof row.default_model === 'string' ? row.default_model : '';
  form.value = {
    id: typeof row.id === 'string' ? row.id : '',
    name: typeof row.name === 'string' ? row.name : '',
    url: typeof row.base_url === 'string' ? row.base_url : '',
    transport: typeof row.transport === 'string' ? row.transport : 'chat_completions',
    defaultModel,
    models: modelsText(row).split('\n').filter((v) => v && v !== defaultModel).join('\n'),
    keyEnv: typeof row.key_env === 'string' ? row.key_env : '',
  };
  showForm.value = true;
}

async function save(): Promise<void> {
  busy.value = true;
  error.value = '';
  message.value = '';
  try {
    const payload: Record<string, unknown> = {
      id: form.value.id, name: form.value.name, url: form.value.url,
      transport: form.value.transport, defaultModel: form.value.defaultModel,
      models: form.value.models.split(/\r?\n/).map((v) => v.trim()).filter(Boolean),
      keyEnv: form.value.keyEnv,
    };
    const action = editing.value === null ? addProvider : editProvider;
    assertOk(await action(payload), '保存失败');
    showForm.value = false;
    message.value = '预设已保存';
    await load();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

async function confirmRemove(): Promise<void> {
  const row = removing.value;
  if (!row) return;
  busy.value = true;
  removing.value = null;
  try {
    assertOk(await removeProvider({ id: row.id }), '移除失败');
    message.value = '预设已移除（不会删除已导入 Hermes 的配置）';
    await load();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

const columns: DataTableColumns<Provider> = [
  {
    key: 'name', title: '名称', minWidth: 140,
    render: (row) => h('div', null, [
      h('span', { class: 'acct-label' }, row.name ?? '—'),
      typeof row.key_env === 'string' && row.key_env ? h('div', { class: 'cell-sub' }, `密钥变量 ${row.key_env}`) : null,
    ]),
  },
  { key: 'id', title: '标识', minWidth: 140, render: (row) => h('code', null, String(row.provider ?? row.id ?? '—')) },
  { key: 'transport', title: '协议', width: 160, render: (row) => String(row.transport ?? '—') },
  {
    key: 'default', title: '默认模型', minWidth: 160,
    render: (row) => {
      const models = Array.isArray(row.models) ? row.models : [];
      return h('div', null, [
        h('span', null, String(row.default_model ?? '—')),
        models.length > 1 ? h('div', { class: 'cell-sub' }, `另有 ${models.length - 1} 个模型`) : null,
      ]);
    },
  },
  {
    key: 'actions', title: '操作', width: 220, fixed: 'right',
    render: (row) => canWrite.value
      ? h(NSpace, { size: 'small' }, { default: () => [
          h(NButton, { size: 'tiny', quaternary: true, onClick: () => copyCommand(row) }, { default: () => '复制配置命令' }),
          h(NButton, { size: 'tiny', quaternary: true, onClick: () => openEdit(row) }, { default: () => '编辑' }),
          h(NButton, { size: 'tiny', quaternary: true, type: 'error', onClick: () => { removing.value = row; } }, { default: () => '移除' }),
        ] })
      : h('span', { class: 'cell-sub' }, '只读'),
  },
];

onMounted(load);
</script>

<template>
  <section class="view">
    <PageHeader title="供应商" subtitle="管理可导入 Hermes 的模型预设；此处只保存环境变量名，不保存密钥正文">
      <template #actions>
        <n-button v-if="canWrite" type="primary" :loading="busy" @click="openCreate">新增预设</n-button>
        <n-button secondary :loading="loading" @click="load">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="message" type="success" :closable="true" @close="message = ''">{{ message }}</n-alert>
    <n-alert v-if="error" type="error" :closable="true" @close="error = ''">{{ error }}</n-alert>
    <n-alert type="info" :closable="false">
      仅展示网页预设。密钥请通过 <code>keyEnv</code> 指向本地环境变量，控制台不会接收或保存密钥值。
    </n-alert>

    <n-card :bordered="false" size="small">
      <n-data-table v-if="rows.length" size="small" :columns="columns" :data="rows"
        :row-key="(row: Provider) => String(row.id)" :scroll-x="900" :bordered="false" />
      <div v-else class="empty">尚未配置供应商预设。</div>
    </n-card>

    <n-modal v-model:show="showForm" preset="card" :title="editing === null ? '新增供应商预设' : '编辑供应商预设'" style="max-width: 620px">
      <n-form label-placement="top" :model="form" size="small">
        <n-form-item label="标识（小写字母开头，最多 31 字符）" required>
          <n-input v-model:value="form.id" :disabled="editing !== null" placeholder="例如 deepseek" />
        </n-form-item>
        <n-form-item label="显示名称" required><n-input v-model:value="form.name" placeholder="例如 DeepSeek" /></n-form-item>
        <n-form-item label="API Base URL" required><n-input v-model:value="form.url" placeholder="https://api.example.com/v1" /></n-form-item>
        <n-form-item label="API 协议" required>
          <n-select v-model:value="form.transport" :options="[
            { label: 'chat_completions', value: 'chat_completions' },
            { label: 'anthropic_messages', value: 'anthropic_messages' },
            { label: 'codex_responses', value: 'codex_responses' },
          ]" />
        </n-form-item>
        <n-form-item label="默认模型 ID" required><n-input v-model:value="form.defaultModel" placeholder="例如 deepseek-chat" /></n-form-item>
        <n-form-item label="额外模型（每行一个）"><n-input v-model:value="form.models" type="textarea" :rows="3" /></n-form-item>
        <n-form-item label="密钥环境变量名">
          <n-input v-model:value="form.keyEnv" placeholder="例如 DEEPSEEK_API_KEY（只填变量名，不要填密钥）" />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button size="small" @click="showForm = false">取消</n-button>
          <n-button size="small" type="primary" :loading="busy" @click="save">保存</n-button>
        </n-space>
      </template>
    </n-modal>

    <n-modal :show="removing !== null" preset="card" title="移除预设" size="small" style="max-width: 440px" @update:show="(value: boolean) => { if (!value) removing = null; }">
      <p>确认移除「{{ removing?.name }}」的网页预设？不会删除已导入 Hermes 的配置。</p>
      <template #footer>
        <n-space justify="end">
          <n-button size="small" @click="removing = null">取消</n-button>
          <n-button size="small" type="error" :loading="busy" @click="confirmRemove">确认移除</n-button>
        </n-space>
      </template>
    </n-modal>
  </section>
</template>
