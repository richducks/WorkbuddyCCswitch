import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import Components from 'unplugin-vue-components/vite';
import { TDesignResolver } from '@tdesign-vue-next/auto-import-resolver';

// 开发期把同源请求转发给本地控制台（生产由 Flask 同源提供页面与 /api）。
// 注意：控制台对 POST 校验 Origin，经 Vite 代理发出的写请求会被拒绝——写操作请对构建产物（/v2/）验证。
const devTarget = process.env.WB_DEV_API ?? 'http://127.0.0.1:18080';

export default defineConfig({
  base: '/v2/',
  plugins: [
    vue(),
    // TDesign 组件按需引入：模板里直接写 <t-xxx>，样式随组件加载，产物不携带未使用的组件。
    Components({
      resolvers: [TDesignResolver({ library: 'vue-next' })],
      dts: 'src/components.d.ts',
    }),
  ],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: devTarget, changeOrigin: false },
      '/usage': { target: devTarget, changeOrigin: false },
    },
  },
  build: {
    // 产物直接落到 Flask 的静态目录（与镜像内 /app/app/static/dist 同一相对位置）：Flask 在 /v2/ 同源提供，
    // Dockerfile 的 COPY app/ 自然带上，宿主机/E2E 也无需额外复制；目录已 gitignore，不入库。
    outDir: '../../../app/static/dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
    // TDesign 组件库体积较大，单 chunk 超过默认 500kB 告警线属预期。
    chunkSizeWarningLimit: 1200,
  },
});
