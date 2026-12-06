import { createRouter, createWebHashHistory } from 'vue-router';
import StatusView from './views/StatusView.vue';
import UsageView from './views/UsageView.vue';

// hash 路由：Flask 只需提供 /v2/ 与 /v2/assets/*，不引入 SPA 回退路由；
// 深链（/v2/#/usage）与登录回跳 next=/v2/ 均可用。页面静态导入，单 chunk，避免会话过期时懒加载拿到登录页 HTML。
export const router = createRouter({
  history: createWebHashHistory('/v2/'),
  routes: [
    { path: '/', redirect: '/status' },
    { path: '/status', name: 'status', component: StatusView, meta: { title: '状态' } },
    { path: '/usage', name: 'usage', component: UsageView, meta: { title: '用量' } },
    { path: '/:pathMatch(.*)*', redirect: '/status' },
  ],
});
