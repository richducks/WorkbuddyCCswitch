<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue';
import type { TableProps } from 'tdesign-vue-next';
import type { Account } from '../api/types';
import { useSummary } from '../composables/useSummary';
import { daysLeft, fmtClock, fmtExpire, fmtQuota, fmtTime } from '../format';

const POLL_MS = 30_000;
const { state, refresh } = useSummary();
let timer: number | undefined;
onMounted(() => {
  refresh();
  timer = window.setInterval(() => {
    if (!document.hidden) refresh();
  }, POLL_MS);
});
onUnmounted(() => window.clearInterval(timer));

const accounts = computed<Account[]>(() => state.summary?.accounts ?? []);
// 总池剩余：仅统计已确认额度的账号，口径与旧入口「微信账号池」卡片一致。
const pool = computed(() => {
  let remaining = 0;
  let total = 0;
  for (const a of accounts.value) {
    if (a.quota?.known) {
      remaining += a.quota.remaining ?? 0;
      total += a.quota.total ?? 0;
    }
  }
  return { remaining, total };
});
const checkedToday = computed(() => accounts.value.filter((a) => a.checkin.status === 'success').length);
const confirmedToday = computed(() => accounts.value.filter((a) => a.checkin.status).length);
const snapshotAt = computed(() => (state.summary?.updatedAt ? fmtClock(state.summary.updatedAt) : '—'));

// 到期预警条：7 天/3 天内积分到期与登录凭据到期并列提示（同旧入口 renderExpiry）。
const expiry = computed<{ level: 'error' | 'warning'; text: string } | null>(() => {
  const e = state.summary?.expiry;
  const w3 = e?.within3d;
  const w7 = e?.within7d;
  const cred = state.summary?.credExpiry?.count ?? 0;
  if (!w7?.accounts && !cred) return null;
  const parts = [`7 天内到期 ${fmtQuota(w7?.quota ?? 0)} 积分（${w7?.accounts ?? 0} 个账号）`];
  if (w3?.accounts) parts.push(`，其中 3 天内 ${fmtQuota(w3.quota)} 积分（${w3.accounts} 个账号）`);
  if (e?.earliestAt) parts.push(` · 最早 ${fmtTime(e.earliestAt)}`);
  if (cred) {
    const earliest = state.summary?.credExpiry?.earliestAt;
    parts.push(`；登录凭据 ${cred} 个账号 7 天内到期${earliest ? `（最早 ${fmtTime(earliest)}）` : ''}`);
  }
  return { level: w3?.accounts ? 'error' : 'warning', text: parts.join('') };
});

function asAccount(row: unknown): Account {
  return row as Account;
}

function stateMeta(a: Account): { theme: 'success' | 'warning' | 'danger' | 'default'; label: string } {
  // 网关快照的 state 以 'active' 表示可调度（同旧入口 state==='active' 判定），其余原样展示。
  if (!a.loaded) return { theme: 'default', label: '未加载' };
  if (a.reserveBlocked) return { theme: 'warning', label: '保留线暂扣' };
  if (a.schedulingEnabled === false) return { theme: 'default', label: '已停用调度' };
  switch (a.state) {
    case 'active':
      return { theme: 'success', label: '可调度' };
    case 'error':
      return { theme: 'danger', label: '异常' };
    default:
      return { theme: 'default', label: a.state || '?' };
  }
}

function quotaMeta(a: Account): { percent: number; label: string; reserve: string } {
  const q = a.quota;
  if (!q?.known || q.remaining == null || q.total == null || q.total <= 0) {
    return { percent: 0, label: '额度未知', reserve: '' };
  }
  const percent = Math.max(0, Math.min(100, Math.round((q.remaining / q.total) * 100)));
  return {
    percent,
    label: `${fmtQuota(q.remaining)} / ${fmtQuota(q.total)}`,
    reserve: `保留 ${fmtQuota(q.reserve)}`,
  };
}

function checkinTheme(a: Account): 'success' | 'danger' | 'warning' | 'default' {
  switch (a.checkin.status) {
    case 'success':
      return 'success';
    case 'failed':
    case 'missed':
      return 'danger';
    case 'pending':
    case 'running':
      return 'warning';
    default:
      return 'default';
  }
}

function livenessMeta(a: Account): { theme: 'success' | 'danger' | 'default'; label: string } {
  switch (a.liveness?.state) {
    case 'online':
      return { theme: 'success', label: '在线' };
    case 'offline':
      return { theme: 'danger', label: '离线' };
    case 'unknown':
      return { theme: 'default', label: '未知' };
    default:
      return { theme: 'default', label: '—' };
  }
}

function credentialRisk(a: Account): string {
  const left = daysLeft(a.credentialExpireAt);
  if (!a.credentialExpireAt || left > 7) return '';
  return left === 0 ? '登录凭据已到期' : `登录凭据 ${left} 天后到期`;
}

const columns: TableProps['columns'] = [
  { colKey: 'label', title: '账号', cell: 'label', minWidth: 180 },
  { colKey: 'state', title: '状态', cell: 'state', width: 120 },
  { colKey: 'quota', title: '剩余 / 总额', cell: 'quota', minWidth: 220 },
  { colKey: 'checkin', title: '签到', cell: 'checkin', width: 140 },
  { colKey: 'liveness', title: '在线', cell: 'liveness', width: 90 },
  { colKey: 'expire', title: '到期', cell: 'expire', width: 190 },
];
</script>

<template>
  <section class="view" data-testid="view-status">
    <div class="view-head">
      <div>
        <h1 class="view-title">账号池状态</h1>
        <p class="view-sub">
          快照更新于 {{ snapshotAt }}
          <template v-if="state.summary?.version"> · 网关版本 {{ state.summary.version }}</template>
        </p>
      </div>
      <t-button variant="outline" theme="default" :loading="state.loading" @click="refresh()">刷新</t-button>
    </div>

    <t-alert v-if="expiry" :theme="expiry.level" message="到期预警" :close="false" class="status-banner">
      {{ expiry.text }}
    </t-alert>

    <div class="kpis">
      <div class="kpi">
        <div class="kpi-v">{{ accounts.length }}</div>
        <div class="kpi-k">已接入账号</div>
      </div>
      <div class="kpi">
        <div class="kpi-v">{{ fmtQuota(pool.remaining) }}</div>
        <div class="kpi-k">总池剩余积分（总额 {{ fmtQuota(pool.total) }}）</div>
      </div>
      <div class="kpi">
        <div class="kpi-v">{{ checkedToday }} <span class="kpi-den">/ {{ confirmedToday }}</span></div>
        <div class="kpi-k">今日已签到 / 已确认</div>
      </div>
      <div class="kpi">
        <div class="kpi-v">{{ state.summary?.sessions?.length ?? '—' }}</div>
        <div class="kpi-k">进行中的会话</div>
      </div>
    </div>

    <t-card class="panel" :bordered="false" header-bordered>
      <template #header>
        <div class="panel-head">
          <span>账号列表</span>
          <span class="panel-sub">共 {{ accounts.length }} 个</span>
        </div>
      </template>
      <t-loading :loading="state.loading && !state.summary" show-overlay>
        <t-table
          v-if="accounts.length"
          row-key="file"
          size="small"
          bordered
          hover
          class="acct-table"
          :data="accounts"
          :columns="columns"
        >
          <template #label="{ row }">
            <div class="acct-name">
              <span class="acct-label">{{ asAccount(row).label }}</span>
              <t-tag v-if="asAccount(row).nickname" size="small" variant="light" class="acct-nick">{{ asAccount(row).nickname }}</t-tag>
              <t-tag v-if="asAccount(row).checkinOnly" size="small" variant="light" theme="warning">仅签到</t-tag>
            </div>
          </template>
          <template #state="{ row }">
            <t-tag size="small" variant="light" :theme="stateMeta(asAccount(row)).theme">{{ stateMeta(asAccount(row)).label }}</t-tag>
          </template>
          <template #quota="{ row }">
            <div class="quota">
              <div class="quota-row">
                <span class="quota-num">{{ quotaMeta(asAccount(row)).label }}</span>
                <span v-if="quotaMeta(asAccount(row)).reserve" class="quota-sub">{{ quotaMeta(asAccount(row)).reserve }}</span>
              </div>
              <t-progress
                :percentage="quotaMeta(asAccount(row)).percent"
                :show-info="false"
                size="small"
                :stroke-width="6"
                class="quota-bar"
              />
            </div>
          </template>
          <template #checkin="{ row }">
            <t-tag size="small" variant="light" :theme="checkinTheme(asAccount(row))">{{ asAccount(row).checkin.label }}</t-tag>
            <div v-if="asAccount(row).checkin.nextAt" class="cell-sub">下次 {{ fmtClock(asAccount(row).checkin.nextAt) }}</div>
          </template>
          <template #liveness="{ row }">
            <t-tag size="small" variant="light" :theme="livenessMeta(asAccount(row)).theme">{{ livenessMeta(asAccount(row)).label }}</t-tag>
          </template>
          <template #expire="{ row }">
            <template v-if="fmtExpire(asAccount(row).expireAt)">
              <span class="expire" :class="`expire--${fmtExpire(asAccount(row).expireAt)?.level || 'ok'}`">
                {{ fmtExpire(asAccount(row).expireAt)?.text }}
              </span>
            </template>
            <span v-else class="cell-sub">—</span>
            <div v-if="credentialRisk(asAccount(row))" class="cell-sub cell-warn">{{ credentialRisk(asAccount(row)) }}</div>
          </template>
        </t-table>
        <div v-else class="empty">尚无已接入账号。</div>
      </t-loading>
    </t-card>

    <!-- 窄屏：表格横向不可读，改为卡片列表 -->
    <ul v-if="accounts.length" class="acct-cards" aria-label="账号列表">
      <li v-for="a in accounts" :key="a.file" class="acct-card">
        <div class="acct-card-head">
          <span class="acct-label">{{ a.label }}</span>
          <t-tag size="small" variant="light" :theme="stateMeta(a).theme">{{ stateMeta(a).label }}</t-tag>
        </div>
        <dl class="acct-card-body">
          <div><dt>剩余 / 总额</dt><dd>{{ quotaMeta(a).label }}</dd></div>
          <div><dt>签到</dt><dd>{{ a.checkin.label }}</dd></div>
          <div><dt>在线</dt><dd>{{ livenessMeta(a).label }}</dd></div>
          <div><dt>到期</dt><dd>{{ fmtExpire(a.expireAt)?.text ?? '—' }}</dd></div>
        </dl>
      </li>
    </ul>
  </section>
</template>
