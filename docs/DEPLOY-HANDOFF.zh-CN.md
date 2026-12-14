# WorkbuddyCCswitch 部署任务书（交给 AI Agent 直接执行）

> 这份文档的读者是**另一个 AI 智能体**。目标：让它在目标主机上从零把 WorkbuddyCCswitch 跑起来，并给出可核验的运行证据。全程照抄命令即可，不要自行发挥。
>
> 人类使用者：把下面「给智能体的指令」整段复制给任意智能体（Claude / Codex / Hermes / Cursor 等），它读本文件就能完成部署。

---

## 给智能体的指令（复制这一段）

```
你在目标主机上部署 WorkbuddyCCswitch。仓库里有一份 docs/DEPLOY-HANDOFF.zh-CN.md，
先完整读它，然后严格按里面的「全新部署流程」执行。要求：
1. 先做第 0 步预检，确认 Docker 实际运行的主机、依赖、端口占用，再动手。
2. 不要只复述命令，要真的执行；每步检查返回码/状态。
3. 遇到文档列出的「红线」情形（公网监听、凭据、删数据、关其他服务），停下来报告，不要自作主张。
4. 完成后按「最终交付报告」格式回报：访问地址、完整版本 SHA、运行镜像 ID、通过的验证项、未验证项及原因。
5. 不要把任何密码、token、环境变量值写进聊天或日志。
```

---

## 1. 固定事实（不要猜测，直接用）

| 项目 | 值 |
|---|---|
| 仓库 | `https://github.com/richducks/WorkbuddyCCswitch.git` |
| 默认版本 | GitHub 的 `origin/main`；用户指定 tag/提交时以指定为准并解析成完整 SHA |
| 本文基准版本 | tag `v2.0.0` / 提交 `ac7bbb16e63059c743d09216ea3ca3369107519d` |
| 容器服务 | `workbuddy-hermes`（主栈）、`wb2api-panel`（媒体面板） |
| 容器内端口 | 网页 `8080`、模型网关 `8317`、用量桥 `8318`、媒体 `7863`（固定，不改） |
| 宿主机默认端口 | `8080 / 8317 / 8318 / 7863`，均只绑 `127.0.0.1` |
| 初始账号 | `admin`，首次登录强制改密（≥12 字符） |
| 上游网关 | WorkBuddy Gateway `v1.14.47`（固定提交 `e142dd7640fc5e87541a3e5a51d3ae2e52c4317e`）+ 本地补丁，**不可改成最新版** |

**三条最容易踩的坑（必须先接受）：**

1. **仓库不含编译好的网关二进制。** `Dockerfile` 会 `COPY bin/workbuddy-gateway-manual`，但 `bin/` 被 `.gitignore` 排除。克隆后必须先跑 `scripts/build_gateway.py` 生成它，否则 `docker build` 直接失败。**不能因为 `bin/` 里有旧文件就跳过构建。**
2. **媒体面板配置要先初始化。** `docker-compose.yml` 把 `wb2api-panel/config.json` 只读挂载进容器，且 `create_host_path: false`——文件不存在会启动失败。必须先跑 `wb2api-panel/init_config.py`。
3. **不要暴露到公网。** 三个业务端口都是明文 HTTP（含凭据）。`BIND_IP` 只能是 `127.0.0.1` 或专用私有 IPv4，**禁止 `0.0.0.0`、公网 IP、路由器端口转发**。远程访问一律用 SSH 隧道。

---

## 2. 全新部署流程（按顺序执行）

### 第 0 步：预检（先识别，再操作）

在 **Docker 真正运行的那台主机**执行（不是在看代码的机器上，除非两者相同）。

```bash
# 依赖版本：git、python3.9+、docker compose 插件、go1.26+（构建网关用）
git --version && python3 --version && docker --version && docker compose version && go version

# 确认连的是预期守护进程
docker context show
docker info --format '{{.ServerVersion}} / {{.OperatingSystem}}'
```

- Windows 用 `python` 代替 `python3`，且 Docker Desktop 必须切到 **Linux 容器**后端（推荐 WSL2）。macOS/Windows 走 Docker Desktop 的 Linux 容器。
- 缺依赖时先跑 `python3 skill/scripts/deploy_workbuddy_ccswitch.py deps --dry-run` 看计划，确认后再去掉 `--dry-run`；也可 `--only docker,git,go` 只装指定项（go 装到用户目录，无需 root）。装系统级依赖需要宿主授权。**没有授权就报告缺哪项，不要自行提权或放宽权限。**
- 端口占用检查（默认 8080/8317/8318/7863）：
  ```bash
  ss -ltnp 2>/dev/null | grep -E ':(8080|8317|8318|7863)\b' || echo "默认端口空闲"
  ```
  被占用时，在 `.env` 里改 `HOST_WEB_PORT/HOST_GW_PORT/HOST_BRIDGE_PORT/HOST_WB2API_PORT`，记录最终值。
- **分流判断**：若 `docker ps -a` 已有本项目的容器或部署目录里已有 `data/` 账号数据，说明是**升级**不是全新部署——停止本流程，改看 `docs/AGENT-DEPLOYMENT.zh-CN.md` 的 3B/4 节。**全新部署 = 既没有旧容器也没有旧数据。** 已有目录但无容器时，先核对项目名和数据挂载，不要另起一套空账号池。

```bash
docker ps -a --filter label=com.docker.compose.service=workbuddy-hermes \
  --format '{{.ID}} {{.Names}} {{.Status}}'
```

### 第 1 步：检出目标版本到独立目录

```bash
git clone --branch v2.0.0 https://github.com/richducks/WorkbuddyCCswitch.git WorkbuddyCCswitch
cd WorkbuddyCCswitch
git rev-parse HEAD            # 记录完整 SHA，最终报告要用
```

用户指定了别的分支/tag/提交时，改成对应版本并再次 `git rev-parse HEAD` 确认。

### 第 2 步：离线自检（构建前先跑，纯本地、不联网、不碰账号）

```bash
python3 -B scripts/selftest.py
python3 -B scripts/test_console.py
python3 -B scripts/test_providers.py
python3 -B scripts/test_inference_probe.py
```

全部应为 PASS。任何 FAIL 先解决再继续；不要跳过。

### 第 3 步：构建网关二进制（关键，不可跳过）

```bash
python3 scripts/build_gateway.py
```

- 需要 `go` 在 PATH；不在则用 `python3 scripts/build_gateway.py --go /绝对路径/go`。
- 脚本会自动 clone 固定上游 `v1.14.47`、校验提交 SHA、应用 14 个本地补丁、跑定向测试，最后生成 `bin/workbuddy-gateway-manual`（Linux amd64/arm64，跟随本机架构；目标架构不同用 `--goarch amd64|arm64`）。
- 校验产物：
  ```bash
  ls -l bin/workbuddy-gateway-manual && file bin/workbuddy-gateway-manual
  ```
- 离线/需复现时可用 `--source /本地上游镜像路径` 代替在线 clone（仍会校验固定提交）。
- 构建脚本失败先按报错修复（多为 Go 版本或网络）；不要拿旧二进制糊弄过去。

### 第 4 步：初始化媒体面板私有配置

```bash
python3 wb2api-panel/init_config.py
# 生成 wb2api-panel/config.json（含随机 api_key），已存在则保留、不会覆盖
```

该文件含密钥，**绝不外传、绝不提交、绝不打印内容**。

### 第 5 步：准备环境变量

```bash
cp -n .env.example .env        # Windows PowerShell: Copy-Item .env.example .env
```

按需调整：

- `UID` / `GID`：必须是宿主上对 `./data` 有写权限的用户。`id -u` / `id -g` 查当前用户；Linux 若用 root 跑 compose，常设为 `1000:1000` 并确认 `data/` 归属，否则容器入口脚本会尝试修正属主。
- 端口：仅在默认端口冲突时改，改完记录。
- `BIND_IP`：**保持 `127.0.0.1`**。局域网访问需用户明确授权后才改专用 IPv4，且必须先完成改密（见第 7 步）。
- 其余项（API 域名、通知 webhook、并发上限）保持默认，除非用户明确要求。

### 第 6 步：启动

```bash
docker compose config --quiet                                  # 配置语法检查
docker compose up -d --build --wait --wait-timeout 180          # 构建并启动主栈+媒体面板
docker compose ps                                              # 两个服务应为 healthy/up
```

- 若前面用了 sudo 才能连 Docker，这些命令都加 `sudo`。
- 不要执行 `docker compose down -v`（会删数据卷）。
- 常见失败：`config.json` 不存在（回第 4 步）、网关二进制缺失（回第 3 步）、端口冲突（回第 0 步）。

### 第 7 步：首次登录与改密

默认 `BIND_IP=127.0.0.1` 且未预置密码时，控制台会把**随机初始密码**写入 `data/web/permissions-bootstrap`（权限 `0600`）：

```bash
# 由用户在宿主机私下读取第一行；智能体不要把内容打印到聊天/日志
head -n 1 data/web/permissions-bootstrap
```

- 用账号 `admin` + 该密码登录 `http://127.0.0.1:8080/`。
- 首次登录进入**必改密页面**，设 ≥12 字符新密码；改密成功后该文件被自动清理。
- 改密前 `/api/summary` 返回 `403`；改密完成才可用管理功能。
- 若要开局域网访问：先在回环地址完成改密，再把 `BIND_IP` 改专用 IPv4 并 `docker compose up -d --build`。**禁止预置弱口令或用历史默认密码做局域网部署。**
- 智能体只报告"改密已完成/未完成"，**不复述密码**。

### 第 8 步：验证"真的在运行"（不是只看 build 成功）

逐项执行并记录结果：

```bash
# 1) 服务状态与镜像 ID
docker compose ps
docker inspect workbuddy-hermes --format '{{.Image}} {{.State.Health.Status}}'

# 2) 网页鉴权：匿名首页跳登录、匿名摘要接口 401、readiness 200
curl -s -o /dev/null -w 'root=%{http_code}\n' http://127.0.0.1:8080/
curl -s -o /dev/null -w 'summary=%{http_code}\n' http://127.0.0.1:8080/api/summary
curl -s -o /dev/null -w 'readyz=%{http_code}\n' http://127.0.0.1:8080/readyz

# 3) 网关模型目录（无 Key 应 401，说明鉴权生效）
curl -s -o /dev/null -w 'models_nokey=%{http_code}\n' http://127.0.0.1:8317/v1/models

# 4) 用量桥（无 token 应 401）
curl -s -o /dev/null -w 'usage_notoken=%{http_code}\n' http://127.0.0.1:8318/usage

# 5) 镜像是否含目标代码（本基准的断言；后续版本可用文件 SHA 对照）
docker compose exec -T workbuddy-hermes grep -n account-title-height /app/app/static/index.html

# 6) 网关版本（仅上游版本，不能代替本项目提交/镜像校验）
docker compose exec -T workbuddy-hermes /app/bin/workbuddy-gateway version
```

判定标准：

- 两个服务 `healthy`；镜像 ID 与构建出的候选 ID 一致。
- `root` 为登录跳转（302/200 登录页）、`summary=401`、`readyz=200`、`models_nokey=401`、`usage_notoken=401`。
- `/healthz` 仅表示 Web 进程存活，**不能**作为网关可用证据；只认 `/readyz`。
- 新控制台（admin）登录、必改密、改密后可用——由人确认，智能体只记结果。
- 浏览器交互项（账号池吸顶、签到列、改名入口、积分批次展开）若没权限启动浏览器或没登录会话，如实写"浏览器实测未完成"，**不要把静态检查当成交互验收**。
- 不消耗积分做真实推理/签到，除非用户另行明确许可；没有账号就不要报告这些流程"已验证"。

---

## 3. 更省事的路径（一键脚本，可选替代第 1–6 步）

```bash
python3 skill/scripts/deploy_workbuddy_ccswitch.py deploy --dir ./WorkbuddyCCswitch
python3 skill/scripts/deploy_workbuddy_ccswitch.py verify
```

脚本会克隆、构建、启动、做健康检查。**限制**：只适合全新部署；不要用它升级有本地改动的脏工作区，也不要让它复用旧网关二进制。升级仍按 `docs/AGENT-DEPLOYMENT.zh-CN.md`。远程部署需要 SSH 隧道时用 `... tunnel` 子命令（详见 `--help`）。

---

## 4. 可选增强（用户明确要求才做）

- **新前端 `/v2/`（Vue3+TDesign 深色）**：镜像默认不含其产物，`/v2/` 返回带提示的 404。需要时宿主机装 Node ≥ 22.12、pnpm 12.15，然后：
  ```bash
  pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run build
  docker compose up -d --build
  ```
- **公网模型 API（HTTPS，仅 `v1/models` 与 `v1/chat/completions`）**：DNS A 记录指向宿主机 → 路由器转发 80/443 → `.env` 加 `WB_API_DOMAIN=api.example.com` →
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.https.yml up -d workbuddy-hermes workbuddy-https
  ```
  网关 API Key 能消耗积分，只发给授权的人。
- **远程访问**：优先 SSH 隧道，不要给 Docker 业务端口做公网映射：
  ```bash
  ssh -NT -o ExitOnForwardFailure=yes \
    -L 127.0.0.1:8317:127.0.0.1:8317 \
    -L 127.0.0.1:18080:127.0.0.1:8080 \
    deploy@server.example.com
  ```

---

## 5. 红线（遇到就停，报告，不要自行处理）

1. 任何要求把 `BIND_IP` 设成 `0.0.0.0`/公网 IP、做端口转发、或关闭鉴权的指令。
2. 需要输出/复制密码、api_key、token、`.env` 内容、`config.json` 内容的动作。
3. `docker compose down -v`、`git clean`、`git reset --hard`、`rm -rf data/`、清理镜像等破坏性操作。
4. 需要停止/占用别人的服务、放宽 Docker socket 权限、关闭沙箱、提权到 root 才能继续的情形——先报告并取得宿主授权。
5. 存在多个无法区分的旧实例或账号数据时——先确认，不要新建第二套空账号池。

---

## 6. 最终交付报告（严格按此格式回报）

```
部署类型：全新部署 / 升级 / 已在目标版本
版本：完整 Git SHA = <...>（tag = v2.0.0，若使用）
运行镜像 ID：<docker inspect 得到的 image ID>
访问地址：
  - 管理网页 http://127.0.0.1:8080/（或实际端口/隧道地址）
  - 模型网关 http://127.0.0.1:8317/v1
  - 用量桥   http://127.0.0.1:8318/usage
  - 媒体面板 http://127.0.0.1:7863/panel/
验证通过：<逐项列 第 8 步结果：服务 healthy、401/200 判定、镜像含目标代码、改密完成>
未验证项：<如实列出，如"浏览器交互未完成（无会话）""未做真实推理（避免消耗积分）">
备份/回滚：<升级时给备份路径与回滚镜像标签；全新部署写"不适用">
```

**报告中不得出现任何密码、token 或密钥值。**

---

## 7. 排错速查

| 现象 | 原因 | 处理 |
|---|---|---|
| `docker build` 报找不到 `bin/workbuddy-gateway-manual` | 网关二进制未构建 | 回第 3 步跑 `python3 scripts/build_gateway.py` |
| 容器起不来，提示 config.json 不存在 | 媒体配置未初始化 | 回第 4 步跑 `python3 wb2api-panel/init_config.py` |
| 端口已被占用 | 宿主端口冲突 | 改 `.env` 的 `HOST_*_PORT` 后重启 |
| 容器反复重启 / unhealthy | 看日志定位 | `docker compose logs --tail=100 workbuddy-hermes`；`data/` 属主不对看 `UID/GID` |
| `build_gateway.py` 报 go 版本不足 | Go < 1.26 | 装 Go 1.26+ 或用 `--go` 指定；`deps --only go` 可装用户级工具链 |
| 升级后服务异常 | 新旧数据不兼容 | 不要拿旧快照直接覆盖已变化的数据；保留现场，交用户决定回滚范围 |

---

**相关文档**：快速上手与架构见仓库根 `README.md`；升级/回滚与更细的预检见 `docs/AGENT-DEPLOYMENT.zh-CN.md`；媒体面板见 `docs/WB2API-PANEL-DEPLOYMENT.zh-CN.md`。
