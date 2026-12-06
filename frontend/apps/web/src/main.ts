import { createApp } from 'vue';
// 组件库少量全局样式变量（浅/深两套色板都在这里），深色由 index.html 的 theme-mode="dark" 选定。
import 'tdesign-vue-next/es/style/index.css';
import './styles/theme.css';
import App from './App.vue';
import { router } from './router';

createApp(App).use(router).mount('#app');
