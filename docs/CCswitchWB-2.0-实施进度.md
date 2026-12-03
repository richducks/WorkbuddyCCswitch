# CCswitchWB 2.0 实施进度

> 本文件由自主推进轮次维护。每轮 cron 唤醒后：先读本文档，再执行「当前任务」，
> 完成后更新本文档。规划全文见 `docs/CCswitchWB-2.0-工程治理与跨平台重构规划.md`（§5 任务表）。

## 用户确认的决策（2026-12-02）

1. **执行者分工**：编程实现一律委托 WorkBuddy CLI（codex skill，`codex exec`，pty；
   Hermes 服务上下文中 sandbox 失败时用 `--sandbox danger-full-access`，以 clean git
   status + diff 审查 + 定向测试作为安全边界）。Hermes 负责调度、验收、提交与进度记录。
2. **提交策略**：允许按里程碑 commit（不 push）。S0-01 第一件事就是盘点现有未提交
   改动（23 modified + 4 untracked），按逻辑分组提交为基线。
3. **节奏**：每 2 小时一轮，每轮恰好推进 1 个任务（含验证与 commit + 更新本文档）。
4. **停止条件**：额度门控脚本
   `~/.hermes/profiles/vibe-coding/scripts/ccswitchwb-quota-monitor.py` 输出
   `EXHAUSTED`（可调度余额之和 < 100 分）即停：不做开发，只在本文档记录终止说明。
   输出 `UNKNOWN`（网关不可达）同样不开发，记录原因后等待下一轮。
5. **安全红线**：输出不打印 accessToken/refreshToken/密码，一律 `[REDACTED]`；
   只读字段名、时间戳与 HTTP 状态码。不改 config.json（上游 DisallowUnknownFields）。
   不动其他项目、不部署生产、不删除数据。

## 环境基线

- 仓库：`~/Documents/hermes/VibeCoding/项目文档/CCswitchWB/WorkbuddyCCswitch`
- 构建：`GO=/home/sducks/Applications/go/bin/go python3 scripts/build_gateway.py`，
  然后 `docker compose build`（Python 改动）；Go 测试正则含 `Reserve`。
- 验证：统一入口为 `scripts/verify.py`。在隔离工作树使用按 `requirements-verify.lock` 建立的虚拟环境运行 `python -B scripts/verify.py python frontend compose browser`；其余检查由同一入口执行 `go`、`race`、`images dependencies`、`secrets`。浏览器需先安装 `tests/browser` 的锁定依赖及 Chromium；本机也可通过 `WB_VERIFY_CHROME` 指定现有 Chrome。
- 网关：容器 `workbuddy-hermes`，console 127.0.0.1:18080（额度看板），
  gw 8317，bridge 8318。调度策略 `WB_SCHEDULING_STRATEGY=expireFirst`。
- 额度口径：`/api/summary` 中 loaded + schedulingEnabled + 非 checkinOnly +
  quota.known 且 remaining ≥ reserve 的账号余额之和。**`eligible` 字段不可用**
  （含签到缓存，恒 False）。

## 任务状态

| ID | 优先级 | 状态 | 备注 |
| --- | --- | --- | --- |
| S0-01 | P0 | 完成 | 23 modified + 6 untracked 全量盘点，分组为 5 组提交（a125e32…343c13e）；验证全绿 |
| S0-02 | P0 | 完成 | requirements-lock.txt（python:3.11-slim 解析，44 依赖）；Python 三套件全绿（隔离 venv，coverage 63%）；Go 全测 + `-race` 全绿（新增 tests-reserve-compat.patch 对齐 overlay reserve 策略与上游夹具；gofmt 修正 reserve/pins/credit-batches 三补丁）；E2E scripts/e2e_browser.py 10/10；compose build 通过。发现待裁决：reserve 默认 100 会把耗尽账号一并「名单排除」，上游受控探测路径不再触发（测试已按新策略对齐，生产行为是否豁免探测由用户决定） |
| S0-03 | P0 | DONE（工程基线） | `04cf5f6` 统一验证入口和主线 CI 已通过，见下方复验记录；TypeScript 质检待 S3-01 接入实际工作区。 |
| S1-01 | P0 | BLOCKED（正式验收） | 已有合成验证、镜像归档核验等证据；正式全量加密备份、独立离线副本及双栈恢复未验收。详细进度保留在 `refactor/s1-01-encrypted-backup` 的专项记录。 |
| S1-02 | P0 | IN_PROGRESS | 隔离分支已验证随机初始密码、改密门禁、8 小时绝对会话期限、密码轮换使旧会话失效、角色/CSRF 负向用例及最小认证审计。候选镜像及合成旧认证状态迁移已验证。真实部署兼容和完整审计覆盖未验收。 |
| S1-03 | P1 | IN_PROGRESS | 隔离分支已实现存活/就绪分层、进程/端口/API/授权/媒体独立状态及限时缓存；候选镜像与合成 HTTP 故障验证通过。真实上游推理、部署兼容与稳定性演练待验收。 |
| S1-04 | P1 | 待办 | 统一错误模型 request_id/error_code/stage/retryable/重试预算 |
| S1-05 | P1 | 待办 | 媒体长任务隔离与取消验证 |
| S1-06 | P1 | 待办 | 日志轮转、磁盘告警、ResourceWarning、日志脱敏 |
| S2-01 | P1 | 待办 | Controller 服务化拆分（行为测试先行） |
| S2-02 | P1 | 待办 | /api/v1 契约 + 类型生成 + 旧客户端兼容 |
| S2-03 | P2 | 待办 | 补丁清单归档 |
| S3-01..S3-05 | P1-P3 | 待办 | Vue Web → Tauri → 移动 → 小程序（P1 的 S3-01/S3-02 先行） |
| S4-01..S4-03 | P1-P2 | 待办 | 指标口径、迁移账本、采集结果分析 |
| S5-01 | P2 | 待办 | AI 运维诊断（需独立授权） |

推进顺序：按优先级 P0 → P1 → P2，同优先级按 ID 升序；S0 全部完成后才进 S1。

## 轮次记录

| 轮次 | 时间 | 任务 | 结果 |
| --- | --- | --- | --- |
| 0 | 2026-12-02 | 会话内规划与决策 | 任务清单、门控脚本、cron 建立完成 |
| 1 | 2026-12-02 | S0-01 | 完成。23 modified + 6 untracked 逐文件 diff 审查后分 5 组提交：a125e32 签到重试、af67b6c 面板镜像/部署、0a85754 控制台媒体集成+Vue 导航、343c13e 测试补充、（本轮末）2.0 规划与进度文档。验证全绿：selftest 0 失败、test_console 33 OK、test_permissions 12 OK（临时 venv）、Go build+测试 OK（新签到重试测试被 Checkin 正则覆盖）、docker compose build 双镜像成功。生产容器未动。 |
| 2 | 2026-12-03 | S0-02 | 完成。requirements-lock.txt 由 python:3.11-slim 解析生成（44 依赖）；隔离 venv 跑 Python 三套件全绿（coverage app/ 63%）。Go 全测首轮 8 个上游测试失败：overlay reserve 默认 100 + 夹具 QuotaRemaining=0 触发 reserveBlocked（「账号名单排除」），压掉耗尽账号受控探测路径。委托 codex exec 仅改 5 个 *_test.go 夹具（QuotaRemaining≥reserve 或写临时 reserve.json=0），生成 gateway-overlay/tests-reserve-compat.patch；顺带 gofmt 修正 reserve/pins/credit-batches 补丁的结构体对齐。验证：纯净克隆+11 补丁+overlay 全应用 → gofmt 全干净、全测 ok（8.9s）、`-race` ok（20s）、build_gateway.py OK、compose build OK、E2E scripts/e2e_browser.py（Playwright+系统 Chrome，登录门禁/错误密码/横幅关闭与 sessionStorage 记忆/api 门禁/登出）10/10。生产行为待用户裁决：耗尽账号探测是否豁免 reserve（见任务表 S0-02 备注）。 |

### S0-03：工程基线复验（2026-12-03）

- **依赖与范围**：`04cf5f6` 已进入 `main`；上接 S0-02。统一入口 `scripts/verify.py` 和 `.github/workflows/verify.yml`；`2980c09` 相对该基线仅改 README 和设计文档。未将主工作树的未提交改动纳入复验。
- **主线证据**：[GitHub Actions 47001046530](https://github.com/richducks/WorkbuddyCCswitch/actions/runs/47001046530) 对 `04cf5f6` 的 console、gateway (go)、gateway (race)、images（含依赖扫描）、secrets 五个任务均成功。
- **本机复验**：在基线隔离工作树运行 `scripts/verify.py python frontend compose browser` 和 `scripts/verify.py secrets`，均退出 0。Python 单测 72 项通过，覆盖率 73%，selftest 无失败；旧版 JS、基础及 HTTPS Compose 校验通过；Chrome 360/768/1440 px 均通过登录、状态、用量、CSRF 和登出检查；Gitleaks 无发现。
- **风险与回滚**：本次只验收工程基线，不代表认证分支、实际部署、跨平台运行或正式恢复已通过。此轮仅在 S1-02 隔离工作树同步记录，撤回仅需移除本轮文档差异，无运行时回滚。S1-01 的生产恢复门禁不放行；S1-02 仅继续独立、合成数据验证。

### S1-02：控制台认证加固（2026-12-03）

- **依赖与边界**：以 `2980c09` 为基线，独立工作树，不将现有主工作树改动或 `S1-01` 实验结果合并；不触碰生产。仅预置独立强密码的全新实例兼容免旋转初始化。
- **验证证据**：先测得 6 类新增用例中的会话期限、旧 Cookie、改密失效和最小审计在实现前失败；实现后 `python -B -m unittest scripts.test_permissions` 25 项通过。`scripts/e2e_browser.py` 在 Linux Chrome 用合成数据通过 18 项；覆盖随机初始化、改密后重新登录、登出及 API 拒绝。`scripts/selftest.py`、`scripts/test_console.py` 已用于回归（分别 0 失败、33 项）。
- **剩余风险**：服务的实际 HTTPS/代理接入、候选镜像内文件权限兼容、日志保留和敏感管理动作的完整审计未验收。旧 Cookie 必须重新登录；未改密的历史默认账户必须先回到本机处理。
- **回滚**：未部署时保留独立工作树即可。若今后部署，回退代码前先用隔离快照验证权限库 schema 和已初始化账号；不得用恢复默认密码、删除权限库或直接反向改表作为回滚。

### S1-02：候选暂存快照复验（2026-12-03）

- **证据**：暂存快照统一入口 `python frontend compose browser` 退出 0：Python 85 项通过、总覆盖率 74%，基础/HTTPS Compose 配置校验通过；1440/1280/390 px 真实 Chrome 均通过登录、初始改密、状态、用量、CSRF 拒绝及退出。另独立运行浏览器 E2E 10 项通过。
- **边界**：使用合成数据与临时目录；未读取生产认证库或凭据，未启动、停止、替换生产容器，未调用上游。候选镜像及合成旧认证状态迁移已验证，实际部署兼容仍未验收。
- **回滚**：无运行时改动；候选代码与记录尚未提交。

### S1-02：候选镜像与合成旧状态迁移（2026-12-03）

- **证据**：以工作树全部已跟踪改动生成独立构建快照，结合现有测试 Go 二进制构建候选镜像 `workbuddy-hermes-stack:s1-02-auth-candidate`，镜像 ID `sha256:770668a948e25c74a31c6246c1cc08856093908b7af13e3e94be5f6ff94b22723e74190fa55932f88bc36d6ec`。
- **容器验证**：候选镜像在禁网、只读根文件系统、非 root、`cap_drop ALL` 下运行权限测试，25/25 通过。另用 `04cf5f6` 的权限实现创建仅合成密码的旧状态，候选镜像验证旧回环登录、强制改密、改密后持久重新登录、改密后局域网启动；未改密的生成/旧状态均拒绝局域网启动。
- **风险与边界**：仅验证合成旧状态；未读取或复制生产认证库、`.env`、上游凭据。镜像不是 `latest`，未启动或替换任何运行服务。完整部署链路、真实状态兼容和审计覆盖仍未验收。
- **回滚**：候选镜像使用独立标签；不使用该标签部署即可。未产生生产数据修改，保留原基线 `04cf5f6` 与现有运行镜像 `54af4fd68c50`。

### S1-02：独立复核发现修复（2026-12-03）

- **复核输入**：独立只读审查 `deleg_ee8f90c6` 针对提交 `3ec40a1`，仅发现一项 P2：`.env.example:17` 仍提示固定初始密码 `123456`，与随机 bootstrap/预置密码流程不一致。
- **处置**：当前 `S1-03` 工作树已将 `.env.example:17-18` 改为“全新回环部署读取 `data/web/permissions-bootstrap` 随机初始密码并强制首次改密；局域网部署必须预置 12–256 字符密码”。修复尚未提交，生产未改动。
- **残余风险**：修复文案仍需随 `S1-03` 分支提交并复验；不影响既有认证实现与候选镜像结论。

### S1-03：分层健康检查与共享探针（2026-12-03）

- **依赖与范围**：基于 `3ec40a1` 的独立工作树 `refactor/s1-03-health-probes`。不改网关二进制、上游账号或运行配置。健康接口区分 Web 存活、网关进程、端口/API/授权和媒体状态；媒体故障独立展示，不冒充进程存活。`app/probe.py` 复用原部署脚本的严格 SSE 校验，部署 CLI 保留原显式推理入口。
- **验证证据**：隔离快照统一入口 `python frontend compose browser` 通过，96 项 Python 测试、总覆盖率 75%；基础/HTTPS Compose 通过。360/768/1440 px Chrome 回归通过（登录、会话、状态、用量、CSRF 拒绝与退出）。候选镜像 `workbuddy-hermes-stack:s1-03-health-candidate`，ID `sha256:feae39c1592d8fa3ff3ab1e18cb16936d4fbf752ba14105527962ad66e63b90f`；禁网、非 root、只读根文件系统下 7 项健康测试通过。候选镜像使用本地模拟网关和合成 API key，经实际 HTTP 验证 `/healthz=200`、就绪 `200`、媒体降级及进程停止后 `/readyz=503`。
- **性能证据**：隔离夹具以 10 并发请求 `/readyz` 共 200 次，0 错误；p50=9.625 ms、p95=13.035 ms、max=45.284 ms。本地模拟模型 API 仅被请求 1 次，确认缓存合并生效。该结果为隔离环境指标，不代表生产真实上游延迟。
- **风险与回滚**：进程崩溃的 supervisor 退避仍复用既有实现；尚未做候选镜像的完整部署、真实上游推理与全链路稳定性验收。无生产改动，回滚仅需不采用候选镜像；保留原运行镜像与认证分支。

### S1-03：独立复核阻断修复（2026-12-03）

- **复核输入**：独立只读审查 `deleg_e20571ba` 发现两项发布阻断：独立安装部署 Skill 时 `deploy_workbuddy_ccswitch.py` 从错误位置导入 `probe` 会直接崩溃；`/healthz` 改为 Web liveness 后，Compose healthcheck 仍消费 `/healthz`，网关死亡会被误判为 healthy。另有一项 P2：公共 `/readyz` 在缓存命中时仍逐请求调用媒体状态，LAN 暴露下可放大为资源耗尽；低危信息暴露不作为提交阻断。
- **处置**：部署脚本改为从脚本同目录导入 `probe`，新增 `skill/scripts/probe.py` 并由测试强制与 `app/probe.py` 一致；Compose 主服务 healthcheck 改为消费 `/readyz`，部署手册同步说明 `/healthz` 仅为 Web liveness；健康观察改为 `RLock` 保护的 readiness/observation 双层缓存，媒体状态随 `/readyz` 合并缓存，深拷贝避免缓存被调用方污染，媒体 `MemoryError` 降级为 `unknown`。新增并发合并、缓存不被污染、`MemoryError` 降级及 Compose healthcheck 语义回归测试；`.gitignore` 排除 `tests/browser/node_modules`。
- **复验证据**：`scripts/selftest.py` 通过并新增 Compose healthcheck 断言；定向回归 `scripts.test_health` + `scripts.test_inference_probe` 17 项通过；独立安装目录导入部署脚本成功；统一验证 `python frontend compose browser` 复跑通过，96 项 Python 测试 OK、总覆盖率 75%，基础/HTTPS Compose 与 360/768/1440 px 浏览器回归通过。
- **第二轮复核**：独立只读审查 `deleg_c611fe1c` 结论 `passed=true`，无安全问题、无逻辑错误。复核确认独立安装导入、`/readyz` 媒体并发合并、媒体 `MemoryError` 降级、Compose healthcheck 消费 `/readyz`、无 `/api/health/inference` 公开端点及就绪响应不含凭据六项均解除。残余非阻断建议：`app/probe.py` 的 `response.read()` 如遇 `MemoryError` 会冒泡为 `/readyz=500`（可观测但非优雅降级）；公共 `/readyz` 在非回环绑定时暴露组件状态属低危信息暴露；`app/probe.py` 与 `skill/scripts/probe.py` 仍为同步副本，长期需单一来源。以上建议不在本任务扩大改动，转入后续任务跟踪。

## 终止说明

（额度耗尽时在此追加收尾记录：最后一轮任务、未完成事项、恢复后的接续点。）
