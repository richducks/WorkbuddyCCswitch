import { createRouter, createWebHashHistory } from 'vue-router';
import StatusView from './views/StatusView.vue';
import UsageView from './views/UsageView.vue';
import AccountsView from './views/AccountsView.vue';
import ProvidersView from './views/ProvidersView.vue';
import SessionView from './views/SessionView.vue';
import CheckinView from './views/CheckinView.vue';
import DiagnosticsView from './views/DiagnosticsView.vue';
import SettingsView from './views/SettingsView.vue';

// hash 路由：Flask 只需提供 /v2/ 与 /v2/assets/*，不引入 SPA 回退路由；
// 深链（/v2/#/usage）与登录回跳 next=/v2/ 均可用。页面静态导入，单 chunk，避免会话过期时懒加载拿到登录页 HTML。
export const router = createRouter({
  history: createWebHashHistory('/v2/'),
  routes: [
    { path: '/', redirect: '/status' },
    { path: '/status', name: 'status', component: StatusView, meta: { title: '状态总览' } },
    { path: '/usage', name: 'usage', component: UsageView, meta: { title: '用量分析' } },
    { path: '/accounts', name: 'accounts', component: AccountsView, meta: { title: '账号管理' } },
    { path: '/providers', name: 'providers', component: ProvidersView, meta: { title: '供应商' } },
    { path: '/session', name: 'session', component: SessionView, meta: { title: '会话管理' } },
    { path: '/checkin', name: 'checkin', component: CheckinView, meta: { title: '签到管理' } },
    { path: '/diagnostics', name: 'diagnostics', component: DiagnosticsView, meta: { title: '诊断中心' } },
    { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置' } },
    { path: '/:pathMatch(.*)*', redirect: '/status' },
  ],
});
