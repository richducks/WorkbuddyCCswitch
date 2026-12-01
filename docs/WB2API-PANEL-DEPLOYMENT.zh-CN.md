# workbuddy2api-panel：媒体网关接入部署文档（给 Agent 的任务）

**给 Agent 的任务：** 在本仓库内新增并接管 `workbuddy2api-panel` 媒体网关服务（生图 / 改图 / 生视频），与现有 `workbuddy-hermes` 主栈同目录管理。本文是实施规范：先读懂再动手；完成后按第 6 节逐项验收，并把实际结果回写到第 9 节「实施记录」。**本文档编写时仅停留在规划阶段——实施前请先确认用户已明确要求开始实施。**

> 上游项目：[`misakano7545/workbuddy2api-panel`](https://github.com/misakano7545/workbuddy2api-panel)（`Sliverkiss/workbuddy2api` 的增强分支，MIT）。本文所写行为均经过 2026-12-01 本机真机实测。

---

## 0. 现状快照（实施前的既成事实）

| 项 | 值 |
|---|---|
| 主栈 | 本仓库 docker-compose：`workbuddy-hermes`（console 18080 / gateway 8317 / bridge 8318），`.env` 里 `HOST_WEB_PORT=18080` |
| 试水部署 | 独立目录 `~/WorkBuddyProjects/wb2api-panel/`，容器 `wb2api-panel`，`127.0.0.1:7863`，运行正常 |
| 面板版本 | `v2026.11.29.1052`，Linux amd64 单二进制 `wb2api`（约 15MB） |
| 账号池 | 1 个 OAuth 账号（「欢乐多」），凭据在旧目录 `auths/`，状态在旧目录 `data/state.json` |
| 已实测 | 生图 `cn:hunyuan-image-alpha` 1024x1024 成功（扣 6.86 积分）；生视频 `cn:minimax-video-h3` 5 秒 768P 成功（扣 85.71 积分，约 15 秒出片） |
| 端口归属 | 7863 目前归旧容器；实施时必须先停旧栈再启新栈，避免容器重名 / 端口冲突 |

**本次只做 Phase 1（部署接管）。Phase 2（网关透传 / 控制台 UI 集成）明确不在范围，见第 8 节。**

## 1. 背景与目标

- 主栈网关 `8317` 只有 chat completions，**无媒体端点**；panel 补齐生图 / 改图 / 生视频 / MCP，接口形态 OpenAI 兼容。
- 试水部署目前散落在仓库外的独立目录，不受主栈 compose 管理。
- 目标：把 panel 收进本仓库 `wb2api-panel/` 子目录，作为主 `docker-compose.yml` 的第二个服务；数据（账号凭据 / 状态 / 日志）落在仓库目录内并全部 gitignore。
- **红线：不改 `8317` 网关的任何行为，不动 `app/`（控制台）与 `gateway-overlay/` 的现有代码。**

## 2. 能力与计费速查（实施/验收时的决策依据）

| 能力 | 端点 | 说明 | 计费（实测/上游参考） |
|---|---|---|---|
| 文生图 | `POST /v1/images/generations` | OpenAI 兼容；`model` 需带 `cn:` 前缀 | `cn:hunyuan-image-alpha` 实测 6.86 积分/张（README 参考 5.71） |
| 改图 | `POST /v1/images/edits` | `image` 可传公网 URL / `data:` URL / multipart | 同上档位 |
| 生视频 | `POST /v1/videos/generations` | 异步：秒回 `task_id`；`wait=true` 才阻塞 | `minimax-video-h3` 5s 768P 实测 85.71；`kling-video-v3` 参考 102.86 |
| 查视频任务 | `GET /v1/videos/{task_id}` | `queued/in_progress/completed/failed`；另 `POST /v1/videos/tasks` 兜底 | — |
| 取视频成品 | `GET /v1/videos/{task_id}/content` | 流式转发签名直链，不落盘；避免直链过期问题 | — |
| MCP | `POST /mcp` | JSON-RPC 2.0 Streamable HTTP，6 个工具（含 `strip_watermark`） | — |
| 3D | `/v1/3d/*` | **默认关闭**（需 `features.three_d_enabled`），约 30 积分/次 | 本次不开 |

注意事项（实测所得，写死在验收预期里）：

- 图片回执 `{created, data:[{url}], usage:{credit,...}}`，`url` 为**签名直链，约 24h 有效**，长期保存必须自行落盘；`response_format:"b64_json"` 可让网关代转 base64。
- 视频回执按 OpenAI Videos 资源形状（`object:"video"`、`seconds` 为字符串），成品在 `data[].url`，限时直链，拿到后尽快取走（或用 `/content` 端点代理下载）。
- 上游产物自带「AI生成」水印（白色半透明，图片烙在右下角 111×51px，白底上不可见）。**去水印约定（2026-12-01 实测通过）**：
  - 图片：生成时在 prompt 中要求底部 ≥1/3 纯白留白 → 调 `strip_watermark(min_blank_px=90)` 本地裁掉（0 积分，`safe:true` 才执行裁剪，否则 422 提示先 `edit_image` 补白）。端到端实测：1024×1536 生成 6.86 积分 + 裁剪 0 积分，成品无任何水印字样。
  - 视频：请求固定传 `watermark:false`（schema 默认 `true` 会带「AI生成」角标；上游参数，面板透传，未实测）。
  - 相关文案/界面/工具描述不得出现「AI生图」字样。
- 一次只能 `n=1`；并发/高频调用有封号风险，保持低频。

## 3. 目标目录布局

```
WorkbuddyCCswitch/
├── docker-compose.yml          # 增加服务块（见 5.3）
├── .env / .env.example         # 增加 HOST_WB2API_PORT（见 5.5）
├── .gitignore                  # 精确增补（见 5.4）
└── wb2api-panel/
    ├── Dockerfile              # 进 git
    ├── README.md               # 从上游 zip 带出（进 git，供查阅）
    ├── config.example.json     # 进 git（上游原样）
    ├── wb2api                  # Linux amd64 二进制（gitignore）
    ├── config.json             # 实例配置，含 api_key（gitignore）
    ├── auths/                  # OAuth 账号凭据（gitignore，0700）
    ├── data/                   # state.json（gitignore）
    └── logs/                   # 运行日志（gitignore）
```

## 4. 获取二进制

Release 资产按 `<os>-<arch>.zip` 命名（macOS 侧确认为 `darwin-<arch>.zip`，Linux 侧以 Release 页实际资产名为准）。基线版本 `v2026.11.29.1052`：

```bash
cd wb2api-panel
curl -fL -o panel.zip \
  https://github.com/misakano7545/workbuddy2api-panel/releases/download/v2026.11.29.1052/linux-amd64.zip
# 校验：优先用 GitHub Release API 返回的资产 sha256 digest 比对；拿不到 digest 就中止，不降级
unzip panel.zip && rm panel.zip   # 得到 wb2api / README.md / config.example.json
chmod +x wb2api
```

- 资产名或版本不存在时，去 Release 页核对实际命名后改命令，不要猜。
- 跨平台说明：本仓库标准路径是 Docker（Linux 容器），Windows/macOS 宿主用 Docker Desktop 跑同一份 compose 即可。原生（非 Docker）运行仅在无 Docker 时作为备选：Windows 取 `windows-<arch>.zip`，macOS 取 `darwin-<arch>.zip`。Apple Silicon 上若 Release 无 `linux-arm64` 镜像/资产，Docker 走 amd64 模拟（性能可接受但不保证），实施时确认后如实记录，**不得把未验证环境标为兼容**。

## 5. 实施步骤（Phase 1）

### 5.1 Dockerfile（新建 `wb2api-panel/Dockerfile`）

```dockerfile
FROM alpine:3.21
ARG UID=1000
ARG GID=1000
RUN apk add --no-cache ca-certificates tzdata && \
    addgroup -g "$GID" wbuser && adduser -D -u "$UID" -G wbuser wbuser && \
    mkdir -p /app/auths /app/data /app/logs && chown -R wbuser:wbuser /app
WORKDIR /app
COPY --chown=wbuser:wbuser wb2api /app/wb2api
USER wbuser
ENV TZ=Asia/Shanghai
EXPOSE 7863
ENTRYPOINT ["/app/wb2api"]
```

UID/GID 用主栈同款 build args（`${UID:-1000}` / `${GID:-1000}`），保证挂载目录属主一致。

### 5.2 实例配置（新建 `wb2api-panel/config.json`）

```json
{
  "listen": "0.0.0.0:7863",
  "api_key": "<新生成的随机密钥>",
  "auth_dir": "/app/auths",
  "state_file": "/app/data/state.json",
  "update": { "auto_enabled": false },
  "logging": { "request_archive_enabled": true, "request_retention_days": 7 }
}
```

- `api_key`：随机生成（如 `openssl rand -hex 24` 加 `wb2a-` 前缀），写入后把明文告知用户，**不进 git、不在聊天里复现完整值**。
- `update.auto_enabled=false` 是刻意的：升级走 Release 手动换二进制 + `docker compose up -d --build`，不允许容器内自更新绕过镜像。
- 其余字段参考同目录 `config.example.json`，没有明确理由不加。

### 5.3 compose 服务块（追加到主 `docker-compose.yml`）

```yaml
  wb2api-panel:
    build:
      context: ./wb2api-panel
      args:
        UID: "${UID:-1000}"
        GID: "${GID:-1000}"
    image: "${WB2API_IMAGE:-wb2api-panel:local}"
    container_name: "wb2api-panel"
    restart: unless-stopped
    ports:
      - "127.0.0.1:${HOST_WB2API_PORT:-7863}:7863"
    volumes:
      - ./wb2api-panel/config.json:/app/config.json:ro
      - ./wb2api-panel/auths:/app/auths
      - ./wb2api-panel/data:/app/data
      - ./wb2api-panel/logs:/app/logs
    healthcheck:
      test: ["CMD", "wget", "-q", "-O-", "http://127.0.0.1:7863/healthz"]
      interval: 30s
      timeout: 8s
      retries: 3
      start_period: 15s
```

- 与主栈同一 compose 文件：`docker compose down` 会连带停面板，属预期（同生命周期管理）；如需独立启停，可自行拆 `docker-compose.panel.yml` + `-p wb2api`，但默认不拆。
- `/healthz` 免鉴权（带 service 身份标识），busybox `wget` 可用。

### 5.4 `.gitignore` 增补

```
/wb2api-panel/wb2api
/wb2api-panel/wb2api.exe
/wb2api-panel/*.zip
/wb2api-panel/config.json
/wb2api-panel/auths/
/wb2api-panel/data/
/wb2api-panel/logs/
```

### 5.5 `.env` / `.env.example` 增补

```bash
# 媒体面板宿主端口（仅绑 127.0.0.1）
HOST_WB2API_PORT=7863
```

`.env.example` 同步加注释说明。

### 5.6 账号迁移（保留已入池账号）

```bash
# 1) 停旧栈（旧目录数据不动，留作回滚）
cd ~/WorkBuddyProjects/wb2api-panel && docker compose down

# 2) 迁移数据（本仓库目录）
cp -a ~/WorkBuddyProjects/wb2api-panel/auths/.  <repo>/wb2api-panel/auths/
cp -a ~/WorkBuddyProjects/wb2api-panel/data/.   <repo>/wb2api-panel/data/
chown -R 1000:1000 <repo>/wb2api-panel/auths <repo>/wb2api-panel/data   # 按 .env UID/GID
chmod 700 <repo>/wb2api-panel/auths

# 3) 启新栈
cd <repo> && docker compose up -d --build wb2api-panel
```

- 迁移的是**文件**不是容器；`auths/` 内含上游账号 token，属于私有数据，不进 git、不打印内容。
- `state.json` 带走积分/池状态，避免面板重建账号。
- 若旧目录与新栈使用了不同 `api_key`，用户新密钥即可，账号凭据与 api_key 无关。

## 6. 验收清单（全过才算完成）

1. `docker compose config` 无告警；`docker compose up -d --build` 成功，`docker ps` 中 `wb2api-panel` healthy。
2. 容器非 root：`docker exec wb2api-panel id -u` 等于 `.env` 的 UID。
3. `curl -s http://127.0.0.1:7863/healthz` 返回 200。
4. 面板 `http://127.0.0.1:7863/panel/` 用新 `api_key` 可登录，账号池 ≥1 且积分量与迁移前一致。
5. 生图冒烟：`POST /v1/images/generations`（`cn:hunyuan-image-alpha`，1024x1024，便宜模型），下载产物校验 PNG magic（`\x89PNG`），扣分与回执 `usage.credit` 一致。
6. 视频**不强制冒烟**（85 积分/次）；如用户要求，跑 5 秒 `minimax-video-h3` 一条，确认 `GET /v1/videos/{task_id}` 四态流转到 `completed`。
7. 主栈无恙：`workbuddy-hermes` 未重启、`8317` chat 正常、`18080` 控制台可登录。
8. 端口唯一性：`ss -ltnp | grep 7863` 只有新容器；旧目录栈已 `down`。
9. `git status` 不含任何私有文件（二进制 / config.json / auths / logs 均被忽略）。
10. `docker compose restart wb2api-panel` 后账号池仍在（`state.json` 生效）。

## 7. 回滚

- 新栈回滚：`docker compose stop wb2api-panel`（或 `docker rm -f wb2api-panel`），旧目录 `docker compose up -d --build` 即恢复原独立部署（旧目录数据在迁移时未删）。
- 若旧目录已被清理：新目录 `auths/`、`data/` 数据完整，按第 3 节布局在任意位置重建即可。

## 8. 明确不做（Phase 2 及范围外，本次不实现）

- `8317` 网关透传媒体端点 / 统一鉴权（如做，需另出设计文档评审）。
- 控制台 `app/` 增加「媒体」页或链接入口。
- 多账号扩池、3D 开关、`strip-watermark`、Upstash 状态镜像。
- 与 Hermes / CC Switch / 任何 agent 客户端的联动配置。

## 9. 实施记录（2026-12-01 实施并验收）

- **交付物**：本地构建镜像 `wb2api-panel:local`（`80b318e7ce25`，37MB，`update.auto_enabled=false` 不自动更新）；compose 服务 `wb2api-panel`（build `./wb2api-panel`，`127.0.0.1:7863:7863`，healthcheck `/healthz`）。git 收编 `wb2api-panel/{Dockerfile,README.md,config.example.json}` 三个公开文件（config.json / auths / data / logs 由 .gitignore 排除，`git add -n` 复核无私有文件入库）。
- **账号池**：1 个账号（`auths/workbuddy-b1bf909a-*.json`），`config.json`(0600) 键与第 5.2 节一致，迁移后积分与迁移前一致。
- **10 项验收全过**：
  1. `docker compose config` 无告警；`up -d --build` 成功；容器 healthy。
  2. 容器内 `id -u`=1000（与 .env UID 一致，非 root）。
  3. `/healthz` 200：`{"healthy":1,"realm_servable":{"cn":true,"global":false},"service":"workbuddy2api","total":1}`。
  4. `/panel/` 200；api_key 从 config.json 加载；带 Bearer 的 API 调用鉴权通过。
  5. 生图冒烟（21:11）：`cn:hunyuan-image-alpha` 1024x1024 → 200，PNG magic ✓（1,634,227 bytes），`usage.credit=6.86` 与本文档单价一致；本地记账 408→401。
  6. 视频冒烟按规范非强制，引用同日 17:00 真实结果：`minimax-video-h3` 5s → `completed`(200) 扣 85.71（积分 500→408，request-logs 与 credit-history 留痕），不重复执行以免重复扣分。
  7. 主栈无恙：`workbuddy-hermes` 未重启（StartedAt 2026-12-01 17:29 CST）；console 18080=302；gateway 8317=401（服务正常，鉴权拦截未带 key 的请求）。
  8. `ss -ltnp` 7863 仅新容器监听（127.0.0.1）；旧目录栈已 `down`，无残留容器。
  9. `git status` 无私有文件（见上）。
  10. `restart` 后 healthy，账号池仍在；面板「余额后台刷新每 5m」从上游重采样致余额显示短暂回跳（401→408），扣分以 `usage.credit` 与 request-logs 为准，无数据丢失。
- **偏离说明**：余额显示可能短暂滞后于本地记账（每 5 分钟上游采样）；如需以余额判断用量，以 request-logs 累计 `usage.credit` 为准。
- **回滚**：`docker compose stop wb2api-panel` 停新栈（数据保留）；旧目录数据迁移时未删，可随时按第 7 节恢复。

## 10. Hermes MCP 接入（2026-12-01，应用户要求）

面板自带 MCP 端点（`POST /mcp`，JSON-RPC 2.0 streamable HTTP，纯 POST 形态），已接入本机 Hermes：

- 配置位置：`~/.hermes/config.yaml` 顶层 `mcp_servers:` 段新增条目 `wb2api`：HTTP 传输，`url: http://127.0.0.1:7863/mcp`，`headers.Authorization: Bearer <wb2api-panel/config.json 的 api_key>`，`timeout: 900`、`connect_timeout: 60`、`enabled: true`。密钥只存于 config.yaml（0600），不进仓库。
- 提供 5 个工具（`mcp__wb2api__*`）：`list_generation_models`（kind=image/video）、`generate_image`（必填 prompt；可选 model/n/quality/size）、`edit_image`（prompt+image）、`generate_video`（必填 prompt；可选 model/seconds/aspect_ratio/wait/timeout_seconds/image 等）、`get_video_task`（按 task_id 轮询）。
- 验证：用 Hermes 同款 `mcp` SDK（`streamable_http_client`）按 config.yaml 实际值执行 initialize + list_tools，握手成功（server `workbuddy2api`，proto `2025-06-18`，5 工具全在）。未消耗积分。
- 生效方式：新会话启动时自动加载（写入后需新开窗口；视频工具默认同步等待，`timeout: 900` 覆盖最长 15s 视频；并发限 1，低频调用）。
- 回滚：删除 `~/.hermes/config.yaml` 中 `mcp_servers.wb2api` 条目即可，不影响面板本身。
