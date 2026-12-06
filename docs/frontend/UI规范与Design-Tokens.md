# CCswitchWB 控制台 UI 规范与 Design Tokens（Phase 2）

> 基线：`docs/frontend/前端现状审计报告.md` §8/§9。技术栈：Vue 3 + TypeScript + Vite + **Naive UI** + Pinia + Vue Router + ECharts + Tauri 2。

## 1. 设计原则

1. **视觉连续**：现有 GitHub dark 色值原样映射到新 token，用户不会看到"换了个产品"。
2. **单一组件体系**：只用 Naive UI，不引入 Element Plus / Ant Design Vue / TDesign；不自建可替代 Naive UI 的基础组件。
3. **Token 驱动**：组件库主题由 `NConfigProvider :theme-overrides` 注入；布局与业务自定义样式只读 `--wb-*` CSS Variables，不写死色值。
4. **双主题**：默认深色（沿用 `index.html` 的 `theme-mode="dark"`），支持浅色切换并持久化到 `localStorage`；桌面端沿用同一 token。
5. **不推翻架构**：`api/client.ts`、`api/types.ts`、`format.ts`、hash 路由与静态导入策略保持原样。

## 2. 色板与语义

| Token | 深色值 | 浅色值 | 用途 |
|---|---|---|---|
| `--wb-bg-page` | `#0d1117` | `#ffffff` | 页面底色 |
| `--wb-bg-container` | `#161b22` | `#ffffff` | 卡片/表格容器 |
| `--wb-bg-elevated` | `#1c2330` | `#f6f8fa` | 次级容器、悬浮层 |
| `--wb-bg-component` | `#21262d` | `#f6f8fa` | 控件底色 |
| `--wb-bg-hover` | `#2a313b` | `#eaeef2` | hover |
| `--wb-border` | `#30363d` | `#d0d7de` | 描边 |
| `--wb-border-strong` | `#3d444d` | `#8c959f` | 强描边 |
| `--wb-text-primary` | `#e6edf3` | `#1f2328` | 主文本 |
| `--wb-text-secondary` | `#9ea7b3` | `#59636e` | 次文本 |
| `--wb-text-tertiary` | `#6e7681` | `#818b98` | 占位/禁用 |
| `--wb-brand` | `#58a6ff` | `#0969da` | 品牌、链接、主按钮 |
| `--wb-brand-hover` | `#79b8ff` | `#0550ae` | 品牌 hover |
| `--wb-brand-active` | `#388bfd` | `#0a3069` | 品牌 active |
| `--wb-brand-soft` | `rgba(88,166,255,.16)` | `rgba(9,105,218,.10)` | 品牌浅底 |
| `--wb-success` | `#3fb950` | `#1a7f37` | 成功/在线/可调度 |
| `--wb-warning` | `#d29922` | `#9a6700` | 警告 |
| `--wb-danger` | `#f85149` | `#cf222e` | 错误/离线/异常 |
| 对应 `-soft` | `rgba(...,.16)` | `rgba(...,.10)` | 标签浅底 |

## 3. 尺度 Token

- 间距：`--wb-space-1: 4px` / `-2: 8px` / `-3: 12px` / `-4: 16px` / `-5: 20px` / `-6: 24px` / `-8: 32px`
- 圆角：`--wb-radius-sm: 6px` / `-md: 8px` / `-lg: 12px` / `-pill: 999px`
- 字号：`--wb-font-xs: 12px` / `-sm: 13px` / `-md: 14px` / `-lg: 20px` / `-xl: 24px`
- 阴影：`--wb-shadow-1/2/3`（与旧 `--td-shadow-*` 同值）
- 动效：`--wb-motion-fast: 120ms` / `--wb-motion: 180ms`，统一 `ease`

## 4. 组件映射（TDesign → Naive UI）

| 旧 | 新 | 说明 |
|---|---|---|
| `t-alert` | `n-alert` | `theme` → `type`，`:closable="false"` |
| `t-button` | `n-button` | `variant="outline"` → `quaternary`，`theme="primary"` → `type="primary"` |
| `t-card` | `n-card` | `:bordered="false"` → `:bordered="false"`，header slot 同名 |
| `t-loading` | `n-spin` | `:show="loading"` 包裹内容 |
| `t-progress` | `n-progress` | `type="line"`、`:percentage`、`rail-style` |
| `t-table` | `n-data-table` | `:columns` 用 `DataTableColumns`，slot 名沿用 `colKey` |
| `t-tag` | `n-tag` | `theme` → `type`，`variant="light"` → `bordered=false` |

## 5. 层级与无障碍

- 顶栏 `z-index: 10`；弹层由 Naive UI 自行管理。
- 所有可点击元素有 `title`/`aria-label`；状态 pill 带 `data-testid="gateway-pill"`（E2E 依赖，保留）。
- 焦点态用 `--wb-brand` 描边，不依赖颜色单独传达状态（同时有文字标签）。

## 6. 文件落点

- `frontend/apps/web/src/styles/tokens.css`：token 定义（唯一色值来源）
- `frontend/apps/web/src/styles/app.css`：布局与业务样式（只引用 token）
- `frontend/apps/web/src/theme.ts`：`NConfigProvider` 的 `themeOverrides` 与明暗切换
- `frontend/apps/web/src/stores/useThemeStore.ts`：主题状态持久化

## 7. 验收

- `pnpm --dir frontend run typecheck` 与 `run build` 通过；
- 深色/浅色切换后页面无硬编码 TDesign 色值残留；
- 旧 E2E 的 `data-testid` 全部保留。
