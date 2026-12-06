import { createApp } from 'vue';
import { createPinia } from 'pinia';
import './styles/tokens.css';
import './styles/app.css';
import './charts'; // 注册 ECharts 按需模块（副作用导入）
import App from './App.vue';
import { router } from './router';

// Pinia 在路由之前安装：store 在路由守卫与页面 setup 中均可直接使用。
createApp(App).use(createPinia()).use(router).mount('#app');
