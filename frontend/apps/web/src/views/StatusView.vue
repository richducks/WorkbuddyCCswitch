<script setup lang="ts">
import { computed, h, onMounted, onUnmounted } from 'vue';
import { NProgress, NTag, type DataTableColumns } from 'naive-ui';
import KpiCard from '../components/KpiCard.vue';
import PageHeader from '../components/PageHeader.vue';
import QuotaDistributionChart from '../components/charts/QuotaDistributionChart.vue';
import type { Account } from '../api/types';
import { daysLeft, fmtClock, fmtExpire, fmtQuota, fmtTime } from '../format';
import { useSummaryStore } from '../stores/useSummaryStore';

const POLL_MS = 30_000;
const state = useSummaryStore();
let timer: number | undefined;
onMounted(() => {
  state.refresh();
  timer = window.setInterval(() => {
    if (!document.hidden) state.refresh();
  }, POLL_MS);
});
onUnmounted(() => window.clearInterval(timer));

const accounts = computed<Account[]>(() => state.accounts);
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

type TagType = 'success' | 'warning' | 'error' | 'default';

function stateMeta(a: Account): { type: TagType; label: string } {
  if (!a.loaded) return { type: 'default', label: '未加载' };
  if (a.reserveBlocked) return { type: 'warning', label: '保留线暂扣' };
  if (a.schedulingEnabled === false) return { type: 'default', label: '已停用调度' };
  if (a.state === 'active') return { type: 'success', label: '可调度' };
  if (a.state === 'error') return { type: 'error', label: '异常' };
  return { type: 'default', label: a.state || '?' };
}

function quotaMeta(a: Account): { percent: number; label: string; reserve: string } {
  const q = a.quota;
  if (!q?.known || q.remaining == null || q.total == null || q.total <= 0) {
    return { percent: 0, label: '额度未知', reserve: '' };
  }
  return {
    percent: Math.max(0, Math.min(100, Math.round((q.remaining / q.total) * 100))),
    label: `${fmtQuota(q.remaining)} / ${fmtQuota(q.total)}`,
    reserve: `保留 ${fmtQuota(q.reserve)}`,
  };
}

function checkinType(a: Account): TagType {
  switch (a.checkin.status) {
    case 'success': return 'success';
    case 'failed': case 'missed': return 'error';
    case 'pending': case 'running': return 'warning';
    default: return 'default';
  }
}

function livenessMeta(a: Account): { type: TagType; label: string } {
  if (a.liveness?.state === 'online') return { type: 'success', label: '在线' };
  if (a.liveness?.state === 'offline') return { type: 'error', label: '离线' };
  return { type: 'default', label: '未知' };
}

function credentialRisk(a: Account): string {
  const left = daysLeft(a.credentialExpireAt);
  if (!a.credentialExpireAt || left > 7) return '';
  return left === 0 ? '登录凭据已到期' : `登录凭据 ${left} 天后到期`;
}

// Naive UI 的 DataTable 只给 default/empty/loading 定义 slot 类型，自定义列必须用 render 函数。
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
    render: (a) => {
      const m = stateMeta(a);
      return h(NTag, { size: 'small', type: m.type, bordered: false }, { default: () => m.label });
    },
  },
  {
    key: 'quota', title: '剩余 / 总额', minWidth: 220,
    render: (a) => {
      const m = quotaMeta(a);
      return h('div', { class: 'quota' }, [
        h('div', { class: 'quota-row' }, [
          h('span', { class: 'quota-num' }, m.label),
          m.reserve ? h('span', { class: 'quota-sub' }, m.reserve) : null,
        ]),
        h(NProgress, { percentage: m.percent, showIndicator: false, height: 6, type: 'line', class: 'quota-bar' }),
      ]);
    },
  },
  {
    key: 'checkin', title: '签到', width: 140,
    render: (a) => h('div', null, [
      h(NTag, { size: 'small', type: checkinType(a), bordered: false }, { default: () => a.checkin.label }),
      a.checkin.nextAt ? h('div', { class: 'cell-sub' }, `下次 ${fmtClock(a.checkin.nextAt)}`) : null,
    ]),
  },
  {
    key: 'liveness', title: '在线', width: 90,
    render: (a) => {
      const m = livenessMeta(a);
      return h(NTag, { size: 'small', type: m.type, bordered: false }, { default: () => m.label });
    },
  },
  {
    key: 'expire', title: '到期', width: 190,
    render: (a) => {
      const e = fmtExpire(a.expireAt);
      const risk = credentialRisk(a);
      return h('div', null, [
        e ? h('span', { class: `expire expire--${e.level || 'ok'}` }, e.text) : h('span', { class: 'cell-sub' }, '—'),
        risk ? h('div', { class: 'cell-sub cell-warn' }, risk) : null,
      ]);
    },
  },
];
</script>

<template>
  <section class="view" data-testid="view-status">
    <PageHeader :title="'账号池状态'" :subtitle="`快照更新于 ${snapshotAt}${state.summary?.version ? ` · 网关版本 ${state.summary.version}` : ''}`">
      <template #actions>
        <n-button secondary :loading="state.loading" @click="state.refresh()">刷新</n-button>
      </template>
    </PageHeader>

    <n-alert v-if="expiry" :type="expiry.level" title="到期预警" :closable="false" class="status-banner">{{ expiry.text }}</n-alert>

    <div class="kpis">
      <KpiCard :value="accounts.length" label="已接入账号" />
      <KpiCard :value="fmtQuota(pool.remaining)" :label="`总池剩余积分（总额 ${fmtQuota(pool.total)}）`" />
      <KpiCard :value="`${checkedToday} / ${confirmedToday}`" label="今日已签到 / 已确认" />
      <KpiCard :value="state.summary?.sessions?.length ?? '—'" label="进行中的会话" />
    </div>

    <n-card class="panel" :bordered="false" title="额度分布" size="small">
      <template #header-extra><span class="panel-sub">按剩余比例统计账号数</span></template>
      <QuotaDistributionChart :accounts="accounts" />
    </n-card>

    <n-card class="panel" :bordered="false" title="账号列表" size="small">
      <template #header-extra><span class="panel-sub">共 {{ accounts.length }} 个</span></template>
      <div v-if="state.loading && !state.summary" class="empty"><n-spin size="large" /></div>
      <template v-else>
        <n-data-table
          v-if="accounts.length"
          size="small"
          bordered
          class="acct-table"
          :columns="columns"
          :data="accounts"
          :row-key="(row: Account) => row.file"
          :scroll-x="980"
        />
        <div v-else class="empty">尚无已接入账号。</div>
      </template>
    </n-card>

    <ul v-if="accounts.length" class="acct-cards" aria-label="账号列表">
      <li v-for="a in accounts" :key="a.file" class="acct-card">
        <div class="acct-card-head">
          <span class="acct-label">{{ a.label }}</span>
          <n-tag size="small" :type="stateMeta(a).type" :bordered="false">{{ stateMeta(a).label }}</n-tag>
        </div>
        <dl class="acct-card-body">
          <dt>剩余 / 总额</dt><dd>{{ quotaMeta(a).label }}</dd>
          <dt>签到</dt><dd>{{ a.checkin.label }}</dd>
          <dt>在线</dt><dd>{{ livenessMeta(a).label }}</dd>
          <dt>到期</dt><dd>{{ fmtExpire(a.expireAt)?.text ?? '—' }}</dd>
        </dl>
      </li>
    </ul>
  </section>
</template>
