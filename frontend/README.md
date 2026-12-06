# frontend — 控制台 Web 前端工作区（S3-01）

Vue 3 + TypeScript + Vite + Vue Router + TDesign Vue Next（深色）的 pnpm 工作区。规划见
`docs/CCswitchWB-2.0-工程治理与跨平台重构规划.md`（ADR-001 / S3-01）。

## 目录

- `apps/web` — 控制台单页应用。构建产物输出到仓库的 `app/static/dist/`（`vite.config.ts` 的 `outDir`，不入库），
  镜像靠 `Dockerfile` 的 `COPY app/` 带上，Flask 在 `/v2/` 同源提供（登录、CSRF、RBAC 与旧入口 `/` 完全一致，
  见 `app/permissions.py` 的 `console_v2`）。未构建时 `/v2/` 返回带构建提示的 404，旧入口不受影响。
- `packages/*`、`apps/*`（Tauri 桌面、uni-app 小程序）按后续阶段（S3-02/S3-03）加入，复用同一工作区。

## 开发与构建

```bash
# 安装（锁文件 pnpm-lock.yaml，--frozen-lockfile 保证一致；--prefer-offline 复用本机 store，可离线）
pnpm --dir frontend install --frozen-lockfile --prefer-offline

# 类型检查（vue-tsc）与构建（vite build → app/static/dist）
pnpm --dir frontend run typecheck
pnpm --dir frontend run build

# 本地开发服务器（http://localhost:5173/v2/），/api 与 /usage 代理到 127.0.0.1:18080（WB_DEV_API 可改）
# 注意：控制台对 POST 校验 Origin，经 Vite 代理的写请求会被拒绝；写操作请对构建产物 /v2/ 验证。
pnpm --dir frontend run dev
```

要求：Node ≥ 22.12、pnpm 12.15（`package.json` 的 `packageManager`；`.npmrc` 禁止自动下载其它版本）。

## 约定

- 页面在服务端由 Flask 注入会话 CSRF 令牌到 `meta[name=wb-csrf]`；写请求统一经 `src/api/client.ts` 带 `X-CSRFToken`。
- 路由为 hash 模式（`/v2/#/status`、`/v2/#/usage`），服务端不需要 SPA 回退路由；页面静态导入成单 chunk，
  避免会话过期时懒加载拿到登录页 HTML。
- 深色主题：`index.html` 的 `theme-mode="dark"` 选定 TDesign 深色色板，`src/styles/theme.css` 把品牌/语义色对齐旧入口。
- 组件按需引入（`unplugin-vue-components` + `@tdesign-vue-next/auto-import-resolver`），`src/components.d.ts` 由构建生成并入库，
  供 `vue-tsc` 做模板类型检查。
- API 类型暂为手写的最小描述（`src/api/types.ts`，字段取自 `app/controller.py` 与 `app/services/usage.py`），
  S2-02 API 契约落地后由 openapi 生成类型替换。
