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
| S1-01 | P0 | DEFERRED（用户要求跳过） | 保留已有合成验证和镜像归档证据；不执行正式生产备份、离线副本写入及真实恢复，这些验收项未通过验证。专项记录保留在 `refactor/s1-01-encrypted-backup`。 |
| S1-02 | P0 | 候选完成（已提交 `23f71f3`） | 随机初始密码、改密门禁、8 小时绝对会话期限、密码轮换使旧会话失效、角色/CSRF 负向用例及最小认证审计通过隔离验证；候选镜像及合成旧认证状态迁移已验证；固定树 `747df3d6` 独立双审 PASS。2026-12-06 已随 S3-01 累积镜像部署到 18080，生产 `legacy` 初始密码门禁生效；完整审计覆盖仍未验收。 |
| S1-03 | P1 | 候选完成（已提交 `3276659`） | 存活/就绪分层、进程/端口/API/授权/媒体独立状态及限时缓存随基线提交；候选镜像与合成 HTTP 故障验证通过。2026-12-06 生产 `/readyz` 已实测 200、容器 healthy；真实上游推理和稳定性演练待验收。 |
| S1-04 | P1 | 候选完成（已提交 `23f71f3`） | 三协议 HTTP/终止 SSE 错误契约与每派发重试预算已接线（`error-contract-wiring.patch`）；固定树 `747df3d6` 工程复审确认文档与实现逐条相符。2026-12-06 已随 S3-01 累积镜像部署，专项真实上游验收未完成。 |
| S1-05 | P1 | 候选完成（已提交 `23f71f3`） | `/mcp` 分块转发、断连取消及可重试 429；预留配置（旧版纯数字映射 floor=trigger、批量单锁一次原子替换）及批量确认弹窗修复（混合值不再误报清零）随候选提交；固定树独立工程/产品复审均 PASS。2026-12-06 已随 S3-01 累积镜像部署，专项生产验收未完成。 |
| S1-06 | P1 | 候选完成（已提交 `23f71f3`） | Docker 轮转（local 20m×3）、磁盘监控与 webhook 不落 URL/正文/异常随候选提交；断网合成环境验证日志保留边界与启动日志脱敏。2026-12-06 已随 S3-01 累积镜像部署，真实上游响应和专项生产验收未完成。 |
| S2-01 | P1 | 已合入 main（2026-12-05 merge `211d953`，含凭据到期/在线状态/继续扫码移植 `b10139a`）；accounts 服务拆分完成（2026-12-06 `209f2b9`）；media 拆分刻画基线已提交（2026-12-06 `ed4229d`，实现待 codex 额度恢复） | 下一子项：media 提取实现；2026-12-06 已随 S3-01 累积镜像部署，独立复审与专项生产验收未放行 |
| S2-02 | P1 | 待办 | /api/v1 契约 + 类型生成 + 旧客户端兼容 |
| S2-03 | P2 | 待办 | 补丁清单归档 |
| S3-01 | P1 | 已合入并部署 PoC（2026-12-06 merge `5de4a73`） | Vue Web PoC 已上线 `http://127.0.0.1:18080/v2/`；状态、用量、同源 CSRF/RBAC 与离线构建通过门禁；旧入口 `/` 保留。真实登录态对照/UAT、独立复审和 CI 工作流实跑待完成 |
| S3-02..S3-05 | P1-P3 | 待办 | 渐进迁移页 → Tauri（桌面端脚手架已入库 `5e16941`，见 Phase 7 记录；打包与三端验证未做）→ 移动 → 小程序 |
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

### S1-04：统一错误模型——范围、验收与回滚（2026-12-03 定义）

- **范围**：仅改 `gateway-overlay`（新增 `error_contract.go` 叠加层与 `error-contract.patch` 补丁）和构建脚本 `scripts/build_gateway.py` 的补丁清单/测试正则。Go 网关错误出口在保持 OpenAI（`{"error":{"message","type","code"}}`）与 Anthropic（`{"type":"error","error":{"type","message"}}`）现有形状的前提下，统一附加 `request_id`、`error_code`（内部分类）、`stage`、`retryable`、`elapsed_ms`；流式终端错误与首字节前重放失败事件额外附 `retry_budget`（`stream_replays_used/stream_replays_max`）。不改 Python 控制台、不改生产、不调用真实上游、无凭据进入响应。`all_accounts_cooldown` 等既有错误文案不变，仅扩展字段。
- **验收**：纯净克隆 + 全部补丁（含新增 `error-contract.patch`，置于现有补丁之后）+ overlay 后 `go test` 定向套件（正则新增 `ErrorContract`）通过；`gofmt` 干净；`scripts/build_gateway.py` 构建 linux/amd64 二进制成功；`scripts/verify.py python frontend compose browser` 复跑不劣于 S1-03 基线（96 项 Python 测试、compose、浏览器回归）。
- **回滚**：弃用隔离候选，使用 S1-04 直接基线 `3276659` 的源码与构建产物；不在主工作树删改文件。候选未部署，无运行时、数据库或配置变更需回滚。
- **隔离复验（2026-12-03）**：`scripts/build_gateway.py --go /home/sducks/Applications/go/bin/go` 定向测试及 `linux/amd64` 构建通过；同入口 `--test-suite full` 通过，Go 语句覆盖率 79.8%；新增两个 Go 文件 `gofmt -l` 无输出。`scripts/verify.py python frontend compose browser` 通过，Python 96 项、覆盖率 75%，基础/HTTPS Compose 校验通过，旧控制台 360/768/1440 px 登录、状态、用量、CSRF 拒绝和退出均通过。本轮未部署或调用真实上游。
- **未通过的契约检查**：Messages/Responses 的 SSE 中断、无结束标记 EOF 等分支，以及 Chat 部分上游 SSE 错误分支，仍只发历史字段。现有 `retry_budget` 仅报告 Chat 的首字节前重放，不代表上游调用、账号切换和流重放共用的全链路预算；普通 HTTP 错误与 SSE 中断的 `retryable` 语义也未分清。补齐协议分支与端到端模拟用例之前不标记 DONE。

### S1-04：终止 SSE 兼容性切片（2026-12-03，待独立复核）

- **候选**：仅扩展 Go overlay，在 Chat、Messages、Responses 的终止错误对象里追加诊断字段。合成用例覆盖上游业务错误、账号限制、缺少结束标记的 EOF、网络中断和取消；有正文或工具增量后标记不可重试，失败不伪装成正常结束。首有效数据前的 Chat 重放次数保持原策略，不为 Messages/Responses 新增重放。
- **证据**：固定上游和完整补丁顺序下，定向套件及 `linux/amd64` 构建通过，`--test-suite full` 与 `--test-suite race` 均通过（语句覆盖率均 79.8%）。旧控制台独立复验：Python 96 项通过、75% 覆盖率，旧 JS/基础及 HTTPS Compose 校验及三档浏览器流程通过。仅用合成数据和回环验证，未部署。
- **剩余门槛**：S1-04 仍为 `IN_PROGRESS`。`retry_budget` 只覆盖流重放；网络层 `doUpstreamRequest` 的逐次发送重试、`upstreamChat` 的账号选择与切换、以及重放再次进入 `upstreamChat` 尚无统一请求级预算。不得把流重放字段当作全链路预算或增加既有重试上限。兼容性切片尚待独立复核，回滚沿用上节隔离基线。

### S1-04：全链路重试预算候选（待独立复核）

- **候选**：请求级计数贯穿初次模型发送、网络重试、账号切换、Chat 首有效输出前重放及现有空响应恢复。切换账号不重置或重复扣减计数；HTTP 与终止 SSE 报告一致的 `upstream_attempts_used/max`，继续保留 `stream_replays_used/max`。规划未允许新增重放的协议保持原行为。
- **当前证据**：合成请求覆盖网络重试后转入重放、限流切换、取消及空响应恢复；旧控制台隔离回归重新通过。完整构建入口的定向、全量及竞态结果和独立复核意见待收集，不以 Codex 沙箱内的替代测试替代正式验收。
- **风险与回滚**：单请求跨账号和重放共享网络重试额度，可能比历史按调用单独计数更早停止；复核须确认兼容的终止状态、错误字段及首有效输出后不重放。候选未部署，沿用 `3276659` 隔离基线回滚，不改生产数据或配置。

### S1-04：全链路重试预算与错误契约接线（2026-12-03，候选完成，独立复核已处理）

- **范围**：新增 `gateway-overlay/error-contract-wiring.patch`（7 个上游源码文件，+169/−74），把 `retry_budget.go`/`error_contract.go` 的契约接入实际请求路径；`error_contract.go` 追加 `streamFailureRetryable`；`scripts/build_gateway.py` 补丁清单末尾追加该补丁，并新增 `--source` 本地镜像选项（仍校验固定提交 `e142dd7`，不放宽基线）。不改 Python 控制台、不改生产、未调用真实上游。独立复核修正后 `error-contract.patch`（新增文件总补丁，接线前内容）按原顺序重生成，仅 `retry_budget.go`/`error_contract_retry_test.go` 两段变化。
- **接线点**：
  - 计费：`doUpstreamRequest` 每次 `HttpClient.Do` 前登记一次发送；账号切换、网络重试、Chat 首有效输出前重放及空正文恢复都经同一路径，预算存于请求上下文，切换账号不重置也不重复扣减。
  - 入口：三协议 handler 在首次 `upstreamChat` 前调用 `startModelRetryBudget`（Chat 预留一次重放；空正文恢复仅在开关开启且模型为 `deepseek-v4.1-flash` 时预留一次，账号站点条件仍在 `recoverEmptyResponse` 判定）。
  - 重放：原判定之外增加"预算可负担"（`canReplay`），并登记 `stream_replays_used`；无预算上下文的直接调用保持原判定。
  - 错误出口：`writeUpstreamError`、三协议 handler 直接错误（OpenAI 16 处 / Anthropic 13 处）改用 `WithRequest` 版本；Chat/Messages/Responses 终止 SSE 的账号限制、上游业务错误、中断、无 finish EOF、输出预算五类分支，以及重放失败回退包，均追加 `request_id/error_code/stage/retryable/elapsed_ms/retry_budget`，既有 `message/type/code/status` 与事件名不变。
- **语义决策**：
  1. 预算拒绝即不再发送（硬上限）；请求上下文已取消时不计费（未派发不扣额）。网络重试上限仍取配置快照，按派发（初次派发 + 每次允许的重放）各配一份，与遗留循环完全一致：遗留 `doUpstreamRequest` 对每次 `upstreamChat` 派发各自给予 `retries` 次网络重试，且传输失败终止派发而不轮换账号。总上限 = 派发数 ×（账号数 + 网络重试）+ 可选恢复，即遗留最坏情况的精确上界，未新增、放宽或收紧任何上限。
  2. 预算拒绝重试且上一失败为"请求头未写出"的瞬时错误时，返回标记为可安全重发的原错误（客户端可重试）；初次/重放派发被拒返回 `errUpstreamAttemptBudgetExhausted`（不可重试）。遗留循环耗尽时最后一次安全瞬时失败同样标记为客户端可重试。
  3. HTTP `retryable`：仅 `upstream_network_error` 且请求头/请求体均未写出为 true；其余沿用 `errorRetryable` 表；请求已取消一律 false。
  4. SSE 终止 `retryable`：仅首个有效输出前、非取消、且为瞬时网络读错误或无 finish 的干净 EOF 为 true；已交付任何输出（含推理增量）为 false；空闲读超时按非瞬时处理为 false；账号限制、上游业务码错误、输出预算耗尽、重放失败回退包恒为 false。
- **证据（RED → GREEN）**：接线前定向套件失败——无 `retry_budget`/契约字段、空正文恢复场景 4 次发送、已取消请求被标记可重试；接线后同一套件通过。正式入口 `scripts/build_gateway.py --go … --source <本地镜像>`：定向套件 + `linux/amd64` 构建通过；`--test-suite full` 通过，语句覆盖率 80.1%；`--test-suite race` 通过（21.4 s，无 DATA RACE），覆盖率 80.1%；`gofmt -l` 无输出，`go vet` 干净。二进制 `bin/workbuddy-gateway-manual` sha256 `fd1cdc3e52aa694df29080766a2ff5ff07430355092a74cb236e6ed45f8b4181`，与纯净克隆（14 个补丁、无 overlay 拷贝）按脚本同参数（`-trimpath -buildvcs=false -ldflags='-s -w'`）独立构建逐字节一致。补丁重放：纯净克隆 + 14 个补丁（apply-only，不拷贝 overlay `.go`）后与 overlay 全部 20 个 `.go` 逐文件一致。`scripts/verify.py python frontend compose browser` 通过：Python 96 项、覆盖率 75%，基础/HTTPS Compose 校验通过，旧控制台 360/768/1440 px 登录、状态、用量、CSRF 拒绝与退出通过（不劣于 S1-03 基线）。
- **基线事实修正**：构建脚本与文档固定的上游提交为 `e142dd7`（v1.14.47）；此前后台流程对旧基线克隆应用补丁导致 `checkin.go:26` 失败，属基线漂移而非补丁损坏，按构建脚本顺序在 `e142dd7` 上全部补丁可干净应用。
- **环境限制**：在线 `git clone` 入口在当前网络超时（GitHub 不可达），本轮以 `--source` 指向只读本地镜像完成，入口仍校验固定提交；`verify.py` 需用带 pip/coverage 的隔离 venv 解释器（Hermes 自带解释器缺 pip）。Codex 委派不可用（沙箱禁止 loopback socket，`admin_features_test.go:151`；用量至 2026-12-04 01:56 恢复），本轮未以沙箱结果替代正式验收。
- **独立复核处理（2026-12-03，只读复核 4 条发现，逐条对照源码核实）**：
  1. 采纳——"网络重试额度与账号轮换"：复核断言额度按账号重置，实际 `networkRetriesUsed` 为请求级计数器、已跨账号共享；但核实过程发现真实偏差：额度只配一份 `retries`，被初次派发与重放派发共用，而遗留循环给每次派发各自 `retries` 次，会使重放比历史更早停止（`TestErrorContractChatReplaySharesSendBudget` 旧公式仅 3 次发送，遗留应为 4 次）。修正为按派发配置（见语义决策 1），`saturatingMul` 防止 `MaxInt` 配置溢出；受影响断言按遗留行为更新（账号切换场景 5 次发送、上限 6）。RED：旧公式 + 新期望 3 个用例失败；GREEN：定向套件通过，正式三档重跑全绿。
  2. 不成立——"流式路径懒创建预算且不升级"：源码仅 handler 入口 3 处 `startModelRetryBudget`（`main.go`/`messages.go`/`responses.go`），不存在复核所述的懒创建调用，各入口创建时已带正确的重放标志。
  3. 记录不改——"预算耗尽被归为 `upstream_network_error`"：初次派发被拒仅在超出遗留最坏上界时发生，修正后正常流程不可达，属防御性硬上限；`retryable=false` 正确；`recordModelFailure` 仅累加展示统计，不影响调度。
  4. 记录不改——"退避期取消返回旧错误"：该分支为遗留代码未改动，取消请求经上下文检查与非安全发送错误双重判定恒为 `retryable=false`，契约不受错误文案影响。
- **风险与回滚**：预算上界与遗留最坏情况一致，正常流程不会比历史更早或更晚停止；`errUpstreamAttemptBudgetExhausted` 路径仅作防御。回滚为从构建脚本补丁清单移除 `error-contract-wiring.patch` 并删除该补丁、还原 `error_contract.go`/`retry_budget.go`/`build_gateway.py`，候选未部署，无运行时、数据库或配置需回滚。
- **剩余门槛**：提交与合并由用户决定；真实部署与真实上游验证不在本任务范围。

### S1-05：媒体长任务隔离（2026-12-03，候选完成）

- **基线事实**：`/mcp` 统一入口整体读取上游响应（`response.read()`），等待应答期间客户端断开无法察觉，在途调用数不设上限；`boot.py` 的 waitress 为 16 线程、`channel_timeout=960`。实测（基线代码、真实 waitress 配置、回环假上游）：16 路并发生视频式长调用即占满全部线程，随后 10 次 `/api/summary` 状态查询全部超时（15 s 客户端超时，累计 150 s）。另一项实测：waitress 默认 `channel_request_lookahead=0` 时处理请求期间不读 socket，`waitress.client_disconnected` 探针在客户端 FIN 后 4 s 内仍为 False；设为 1 后 0.5 s 内变为 True。
- **范围**（隔离工作树 `.ccswitchwb-s105-media-isolation`，分支 `refactor/s1-05-media-isolation`，基线 `3276659`；不依赖 S1-04 的未提交 Go 改动）：
  - `app/controller.py`：`media_mcp` 改为按块转发（`HTTPResponse.read1`，Python 3.11 已支持）；新增 `await_upstream_headers`——在上游未应答期间以 1 s 轮询 `select` + 客户端断开探针，断开即关闭上游连接并返回 499；新增进程级在途闸门 `media_mcp_gate`（`WB_MEDIA_MCP_MAX_INFLIGHT`，默认 6，非法或 <1 回退默认），超限不触达上游、直接 `429 {"error","retryable":true,"inflightLimit"}` + `Retry-After: 5`；上游错误、超时、取消、正文耗尽均释放闸门。900 s 上限保持为常量且不可配置，未延长任何超时。
  - `app/permissions.py`：`/mcp` 路由透传 `waitress.client_disconnected` 探针，响应 `direct_passthrough` 流式输出。
  - `app/boot.py`：waitress 增加 `channel_request_lookahead=1`，否则断开探针在请求处理期间永不触发。
  - `docker-compose.yml`/`.env.example`/`README.md`：登记 `WB_MEDIA_MCP_MAX_INFLIGHT` 及语义。`media_proxy`（面板 30 s 短调用）未改动。
- **语义决策**：
  1. 闸门按"在途调用"计数，持有到正文转发结束或异常；被拒绝的调用不进入上游，避免把排队压力转嫁给 wb2api。上限 6 为默认值（16 线程预留 10 个给控制台），可配置。
  2. 取消只释放控制台线程与上游连接，不承诺终止 wb2api 内部任务（上游是否取消由其自身决定，已消耗额度不回退）。
  3. 上游连接错误沿用遗留行为（异常冒泡为 500），本任务不改控制台错误契约。
- **证据（RED → GREEN）**：新模块 `scripts/test_media_isolation.py` 11 项，基线代码 11/11 失败（契约不存在）；候选 11/11 通过，覆盖：JSON 原样转发与协议头透传、401 透传与错误后释放闸门、SSE 分块先于完成到达、上游应答前断开 → 499 且上游观察到连接关闭、正文中断开 → 停止读取并释放、闸门超限 429 不触达上游、上限配置解析、900 s 上限超时仍生效且释放、`boot.py` 的 waitress 配置、真实 waitress 下 6 路长调用在途 + 7 路 429 + 10 并发 `/api/summary` 50 次 P95 ≤ 500 ms（实测最大 9 ms）、原始 socket 断开后上游 5 s 内观察到取消。`scripts/verify.py python`：107 项通过、覆盖率 77%（S1-04 基线 96 项 / 75%）；同一套件在 Python 3.11.16（生产镜像版本）107 项通过。`verify.py compose` 基础/HTTPS 校验通过，变量默认解析为 `6`。
- **风险与回滚**：`channel_request_lookahead=1` 允许 waitress 在处理当前请求时预读同一连接的下一个请求（HTTP/1.1 标准管线语义，最多 1 个），对非管线客户端无影响；超过 6 路并发的 MCP 客户端会收到 429 需重试（此前会排队占满线程）。回滚为还原 `app/controller.py`、`app/permissions.py`、`app/boot.py` 及 compose/env 文档改动；候选未部署，无数据或配置需回滚。
- **剩余门槛**：提交与合并由用户决定；真实 wb2api 与真实 MCP 客户端的联调不在本任务范围（上游 MCP 为纯 POST JSON，当前无 SSE 推送；分块转发用合成 SSE 上游验证）。

### S1-06：容器日志轮转、磁盘告警与 webhook 回归（2026-12-04，隔离候选）

- **范围**：`.ccswitchwb-s106-logs-disk`，基线 `3276659`。两服务显式使用 Docker `local` 日志驱动（`20m` × 3 文件）；启动独立磁盘监视器，检查 Web 和网关数据卷，不依赖 webhook 是否启用；webhook 非成功响应关闭连接，日志仅保留安全状态，不输出 URL、响应正文或异常消息。未改写现有网关配置，未部署候选。
- **验证**：Codex 在基线复现 13 个失败断言；本机真实回环通知测试 14 项、磁盘与 Compose 定向测试 10 项通过。锁定 Python 3.11 环境 `scripts/verify.py python frontend compose browser` 退出 0，109 项通过、覆盖率 78%、基础/HTTPS 配置与浏览器回归通过，本次未出现 `ResourceWarning`。隔离容器无网络、无挂载，输出 80 MiB 合成日志，确认最早标记被淘汰、最新标记仍可读取。Codex 的另一运行环境出现基线亦可复现的 SQLite 连接警告，不据此宣称所有环境已清除 `ResourceWarning`。
- **stdout 轮转补验**（2026-12-04）：Go `serve` 继承容器 stdout，stderr 合并；账号登录等独立捕获路径不变，历史 `logs/stdout.log` 不再打开或裁剪。两项回归在旧实现上分别复现重定向和历史日志被裁剪，修改后连同退避及登录回归共 4 项通过。使用只读源码挂载、`--network none` 的一次性 Python 3.11 容器，实际调用 `Gateway.start()` 和 `Gateway.supervise()`，以合成子进程写入 80 MiB 后退出。Docker `local` 在 `20m × 3` 下淘汰最早标记，保留崩溃前与重启后的 stdout/stderr，历史文件未改动；容器退出 0。此演练不代表真实 Go 上游输出已核验。
- **Go 日志补验（2026-12-04 09:45 CST）**：从固定提交 `e142dd7640fc5e87541a3e5a51d3ae2e52c4317e` 新建临时副本，按本分支 `scripts/build_gateway.py` 的顺序应用补丁及覆盖文件。`go test -count=1 -run 'Redact|LogRetention|DailyLog' .` 14/14 通过，覆盖实际审计写入中合成秘密替换、按日期轮转、活跃文件保护与受管文件筛选。本地构建的 `linux/amd64` Go 二进制在 `docker run --network none --read-only` 隔离容器中用空账号目录、合成配置和临时文件系统实跑 `serve`；两个场景 `/health` 均返回 200。`retentionDays=0` 保留昨日受管日志，`retentionDays=1` 由后台任务清理昨日受管日志；两组均保留 `stdout.log`，标准流与当天文件均有脱敏启用记录，均无本次生成的合成 API/admin key。未模拟真实上游响应，不将启动核验外推为所有日志内容均已脱敏。
- **风险与剩余门槛**：外部采集脚本若追踪旧文件，升级后应改读 `docker compose logs --tail=200 workbuddy-hermes`。同服务的 Go 与 Python 共用 Docker 日志预算。数据卷内的网关文件日志不受 Docker 字节上限约束；原生策略按日期清理受管文件，`retentionDays=0` 禁用自动清理，正值也不限制单日文件大小。候选只提示保留配置，不改运行配置；未部署、未验证真实上游响应，不放行阶段门。
- **回滚**：候选未部署，无运行时回滚。仅撤销 S1-06 的 Compose、启动、网关日志、通知和对应测试与文档增量；保留原有未提交工作、历史日志和配置。若之后需部署回滚，使用经授权的上一候选镜像和 Compose 配置，不手工重置数据卷。

### S1-06：独立复核与新鲜复验（2026-12-04）

- **范围**：只复核 `.ccswitchwb-s106-logs-disk` 相对 `.ccswitchwb-s105-media-isolation` 的 S1-06 增量；独立审查代理只读运行，不读取 `.env`、真实账本或真实上游。本轮额度门控实测 `OK`。
- **定向复验**：`python3 -B -m unittest scripts.test_notify scripts.test_compose_logs scripts.test_disk_watch -v` 实际 24/24 通过，1.456 秒；`git diff --check` 通过。
- **验证环境故障及根因**：Hermes 默认 Python 3.14 无 `pip`；旧 S1-06 venv 因父进程 `PYTHONPATH` 指向 Hermes Python 3.14 site-packages，混入 `browser-harness`/Pillow 13.0.0，与锁定 Pillow 12.3.0 冲突。未跳过 `pip check`，未修改锁文件或全局环境。
- **环境恢复**：在 scratch 新建 CPython 3.11.16 venv；使用 `env -u PYTHONPATH` 按 `requirements-verify.lock` 补齐隔离依赖，`pip check` 返回 `No broken requirements found.`。
- **完整复验**：同一隔离环境执行 `scripts/verify.py python frontend compose browser`，实际 113/113 Python 测试通过，73.232 秒，总覆盖率 80%；旧版前端语法、基础/HTTPS Compose 校验及 360/768/1440px 浏览器登录、会话、用量、CSRF 拒绝和登出流程全部通过。
- **Go 与密钥复验**：新一轮额度门控 `OK` 后，执行 `scripts/verify.py go race secrets` 退出 0。固定上游全量 Go 测试通过，语句覆盖率 79.9%；`-race` 全量通过，无数据竞态，覆盖率 79.8%；Gitleaks 扫描 1.98 MB，无泄漏发现。本轮未构建或部署新镜像。
- **边界**：本轮未修改运行代码、未访问真实上游、未重启服务、未部署；真实告警上游响应仍未验证。独立缺陷审查结果待回传，S1-06 保持 `IN_PROGRESS`，不得据此条提前转 `DONE`。
- **回滚**：本轮仅追加本节复核证据；如需撤回，只移除该段，不触碰其他未提交代码。

### S1-06：独立审查回退修复（2026-12-04）

- **独立审查**：`deleg_f8083c64` 对 S1-06 相对 S1-05 的完整增量给出两项 P1。候选误删了 MCP 在途上限，长调用可占满 16 个 waitress 线程；同时回退了分块转发和客户端断开取消，断开后的调用仍持有控制台线程及上游连接，完整响应还会一次性进入内存。测试文件、waitress lookahead、Flask `direct_passthrough` 和配置文档也随实现被删。主代理逐行对照 S1-05/S1-06 源码后确认两项均成立。
- **最小修复**：仅恢复 S1-05 的 `media_mcp` 隔离实现及配套路由、waitress 参数、`.env.example`、README 和 `scripts/test_media_isolation.py`；保留 S1-06 的 Docker 日志、磁盘监视、webhook 和 stdout 改动，不触碰 Go 网关与生产。
- **RED → GREEN**：修复前恢复回归文件后，定向运行 3 项，均因 `MEDIA_MCP_POLL_SECONDS` 不存在而失败；恢复实现后同 3 项通过，完整 `scripts.test_media_isolation` 11/11 通过，含 6 路长调用下状态查询、429、SSE 分块、头部等待及正文阶段断开取消。测试中的本地假上游连接重置与 `ResourceWarning` 来自断开测试夹具，不能解释为生产无告警。
- **全量复验**：同一干净 Python 3.11 venv 执行 `scripts/verify.py python frontend compose browser` 退出 0，124/124 Python 测试通过，总覆盖率 81%；基础/HTTPS Compose 与 360/768/1440px 浏览器回归通过。第二轮独立只读复审和本候选的隔离 Docker 演练待记录，因此暂不转 DONE。
- **边界**：80 MiB 轮转证据需绑定当前最终候选；webhook 真实 TLS/代理及真实磁盘写满/持续 I/O 故障未验证。真实上游响应脱敏、Go 数据卷文件日志的单日容量上限仍不在本任务验收范围。

### S1-06：最终候选 Docker 轮转复验（2026-12-04）

- **方法**：把当前最终候选源码只读挂载进一次性 `python:3.11-slim` 容器，实际调用当前 `Gateway.start()`/`Gateway.supervise()`；合成网关第一次写入 80 MiB 后以 23 退出，supervisor 重启第二个进程。容器禁网、只读根文件系统、非 root、`cap_drop=ALL`、`no-new-privileges`，不挂载任何真实数据或配置。
- **环境修正**：第一次测试容器的 `/tmp` tmpfs 未显式允许 `exec`，合成网关启动报 `PermissionError`，容器退出 1，未形成通过证据。仅给测试 tmpfs 增加 `exec` 后以同一候选和同一输出量重跑，产品代码未改。
- **结果**：第二次容器退出 0；`docker inspect` 确认 `local`、`max-size=20m`、`max-file=3`。`docker logs` 实际保留 44,007,645 字节；最早标记已淘汰，崩溃前、stderr、重启后及最新标记均存在，supervisor 确实观察到第二个进程，历史 `stdout.log` 内容保持不变。测试结束后仅移除本轮两个明确命名的一次性容器；未触碰运行服务。
- **解释边界**：该结果证明当前 Docker 版本下实际轮转及继承 stdout/stderr 的路径，不证明真实上游响应已脱敏，也不验证真实磁盘写满或持续 I/O 故障。可读日志字节数按实际输出记录，不把配置上限当作实测占用。

### S1-06：中断恢复与集成门槛（2026-12-04）

- **恢复基线**：本工作树仍以 `3276659` 为基础；S1-04 的错误契约、预算实现及构建脚本注册只存在于独立未提交候选中，并未进入 S1-05/S1-06。单工作树全绿不能替代累积候选验收。后续在隔离目录显式汇合并核对文件清单，保留现有工作树及未跟踪源文件，未经授权不提交、不部署。
- **复验**：隔离 Python 3.11 venv 执行 `scripts/verify.py python frontend compose browser` 退出 0；125 项通过、覆盖率 81%，旧 JS 语法、两套 Compose 配置及三个浏览器视口通过。该结果早于下述夹具调整，不作为后续改动的验收结果。
- **夹具修正**：`PYTHONTRACEMALLOC=8` 将 MCP 回归中的未关闭套接字定位到成功复查只断言状态、未消费响应迭代器。改为消费并校验完整响应；在同时开启 tracemalloc 和 `ResourceWarning` 的定向 `MediaMcpTests` 中 9/9 通过，警告计数 0。该证据不替代真实 waitress 或后续完整验证。
- **修正后全量**：在同一 venv 重跑 `scripts/verify.py python frontend compose browser`，退出 0；125/125（72.773 秒）、覆盖率 81%，JS、两套 Compose 配置及 360/768/1440px 浏览器回归通过。本轮完整日志无 `ResourceWarning`；这不等于所有上游断开边界已独立验证。
- **状态及回滚**：`IN_PROGRESS`。独立复审已重发；未更改生产服务，也未放行阶段。当前轮次仅改测试夹具和本节记录，可分别撤回，不影响其他未提交改动。

### S1-01 至 S1-06：累积候选复验（2026-12-04）

- **范围与依赖**：隔离工作树 `.ccswitchwb-s1-integration` 基于 `3276659`（包含 S1-02/S1-03 提交）；纳入 S1-06 工作树的跟踪改动和三项新增测试、S1-04 的 Go 错误契约/重试预算及补丁注册、S1-01 的备份脚本和隔离恢复验证。保留原工作树，不提交、不部署。
- **Python/前端/Compose**：隔离 Python 3.11 环境下 `scripts/verify.py python frontend compose browser` 退出 0：252 项测试通过，覆盖率 81%，未输出 `ResourceWarning`；旧版 JS 语法、基础/HTTPS/合成恢复 Compose 校验及 360/768/1440px 浏览器回归通过。Compose 校验不是实际启动恢复栈。
- **Go**：用固定上游本地镜像和 Go 1.26.11 运行 `scripts/build_gateway.py --source <本地固定上游> --test-suite full` 及 `--test-suite race`，均退出 0；race 覆盖率 80.2%。依赖缓存离线条件下两次构建 `linux/amd64` 网关，SHA-256 相同：`27968b0fd013bb9a176222d9d9452e8ac42a24befa9a6498086cd5026b786748`。不据此声明其他平台可构建。
- **状态和风险**：阶段仍未放行。S1-01 未获正式备份/恢复所需授权，未测真实 RPO/RTO；S1-06 独立复审不以累积回归代替。本轮未执行生产备份、停写或恢复；只读检查时主栈及媒体栈均为 `healthy`。
- **回滚**：候选没有运行态改动，无需回滚生产；若候选不采纳，保留各独立工作树及验证日志，不反向覆盖或删除原有改动。

### S1-01：备份环节延期（用户决定）

- **执行范围**：本轮跳过 S1-01 正式生产备份和恢复验收，不再将其作为其他隔离开发与验证的前置条件。保留已有脚本、合成测试及证据，不停写、不复制生产数据、不写入离线介质、不启动真实恢复栈。
- **验收边界**：不将跳过标记为通过。真实恢复能力、独立离线副本和实际 RPO/RTO 均未验证；任何依赖该保障的生产变更仍须另行确认，最终验收须明列此排除项。
- **恢复执行**：本轮仅更新进度记录，无运行态变更；若以后恢复 S1-01，按专项设计重新确认范围和授权。

### S1-05 / S1-06：MCP 资源生命周期复验（2026-12-04）

- **状态与依赖**：`IN_PROGRESS`，在 S1 累积候选验证。保留独立复审发现：先前分块透传与 429 已恢复，但不完整响应头、等待下一段正文，以及 WSGI 不迭代正文时的资源释放仍未覆盖。
- **修复**：读取期间监测客户端断开并中断上游套接字，保留原 HTTP 解析器、流式转发和限制；响应体显式持有资源，未开始迭代也能关闭，重复关闭不重复释放槽位。
- **证据**：媒体定向 15 项通过，覆盖 Waitress 环回实际断开（无头、半截头、首段后空等）、`HEAD`／`204`／`304`、后续可用槽位、并发 429 与流式输出。`scripts/verify.py python frontend compose browser` 退出 0，256 项（91.650 秒）、覆盖率 81%、`ResourceWarning` 0；旧 JS、三套 Compose 校验、360/768/1440px 浏览器通过。独立复审已派发，未据此放行。
- **风险与回滚**：合成环回不代表真实入口代理、上游及生产部署兼容。代码只改候选 Controller 和合成测试；通过撤回本轮差异即可恢复旧候选，不删除或覆盖其他工作树，无生产回滚。

### S1-05 / S1-06：阻断项整改（2026-12-04）

- **独立复审**：`deleg_4fe971b3` 独立复跑旧候选 15/15，确认断开取消和无正文释放；仍阻断合入。两项原因是 Flask 响应创建失败时资源尚未移交 WSGI，及可配置的在途量超过 Waitress 工作线程预算。保留原裁决，不把修后自测当独立复核。
- **修正与兼容**：响应创建异常时闭合尚未移交的可关闭正文并保留错误路径。Waitress 使用统一的 16 线程常量，MCP 长请求至多 6 个，为其他请求留 10 个线程；既有 1–6 的设定、默认值、`429`/`Retry-After` 与超时不变。旧配置大于 6 时按 6 执行，README 与 `.env.example` 已注明。
- **证据**：响应工厂故障注入与配置边界断言修复前各失败一次，修后媒体 `-m unittest -q scripts.test_media_isolation` 16/16（19.323 秒）；`scripts/verify.py python frontend compose browser` 257/257（99.823 秒）、81% 覆盖率、`ResourceWarning` 0，JS、三套 Compose 校验和三视口浏览器测试均过。Linux Waitress 环回：超范围配置下仍只有 6 个在途媒体请求，额外请求返回可重试的 429；10 路并发共 50 次成功状态查询，定向 P95=100ms、全量 P95=186ms，0/50 失败。未使用真实上游或真实账户。
- **状态、风险与回滚**：仍 `IN_PROGRESS`，待独立复核；未验证生产入口或实际部署。仅在累积候选改应用、测试和示例配置，回滚为撤回本次整改差异；不需要回滚运行服务，也不改变 S1-01 延期范围。

### S1-05 / S1-06：响应交接双失败回归（2026-12-04）

- **前次复核**：`deleg_67f39214` 已确认 Waitress 线程预算与 `/mcp` 客户端合约；仍阻断响应构造与未移交正文关闭同时失败时，关闭异常覆盖原始构造异常。
- **修正与证据**：仅在 Flask 响应构造的异常分支隔离普通清理异常，保留原异常对象。新增合成回归：修复前实际产生 `OSError`，修复后抛出原 `ValueError`；在并发上限为 1 时，下一个 HTTP 请求返回完整 `200` 正文，证明资源槽位可复用。`scripts/verify.py python frontend compose browser` 直接退出 0，Python 258/258、总覆盖率 81%；旧 JS、三套 Compose 和 360/768/1440px 浏览器通过。50 次状态查询全部成功，P95=258ms（门槛 500ms）。
- **独立复审**：`deleg_9135df3e` 复跑媒体定向套件 17/17，确认原始异常对象保留且单槽位可复用，关闭 `/mcp` 路由交接阻断。另记非阻断风险：`app/controller.py:132–140` 流迭代期间若读取与关闭均抛错，关闭异常可能覆盖读取异常；代码审查已确认该路径，本轮未做故障注入，不在交接复审通过范围内。
- **状态、风险与回滚**：修复留在隔离累积候选，S1 未完成整体验收。合成结果不覆盖生产入口及真实上游。若需回滚，只撤回本节对应的 `app/permissions.py` 清理保护和 `scripts/test_media_isolation.py` 新增用例，保留候选其他改动；未提交、未部署，不涉及运行服务回滚。S1-01 仍为明确排除项，不计通过。

### S1 累积候选：独立审查阻断整改（2026-12-04）

- **独立裁决：** `deleg_a541b9b2` 对暂存树 `932701e3c7a894df8cb5bbd1027fea9f8b816dc3` 判定候选提交和生产部署均 FAIL。提交阻断为旧网关无法读取新版 `reserve.json` 对象、批量保留配置中途写失败留下混合值、单账号调高 `floor` 时给常量赋值，以及 S1-01 第 38 节记录与实现不符。
- **RED：** 新增批量故障注入后，旧实现实际把首个账号从 `floor=10/trigger=20` 改成 `91/99`，第二个账号仍为 `30/40`，回归按预期失败。真实 Chromium 在 360px 视口实测 `Assignment to constant variable.`，请求在发送前中断。降级工具测试在未实现模块时以 `ModuleNotFoundError` 失败。首次浏览器命令使用默认 Python 3.14 时缺少 Werkzeug，属于环境失败；改用已有锁定 CPython 3.11 环境后，修复前基线三视口通过，以上缺陷 RED 才成立。
- **最小修复：** 单账号与批量保存共用参数校验；批量路径在同一锁内读取、合并并只做一次原子替换。前端使用可变的局部 `triggerV`，保存失败时恢复两个输入框的上一值。浏览器夹具提供一个合成账号及真实 `/api/reserve` 路由，不连接真实上游。
- **回滚转换：** 新增 `scripts/downgrade_reserve.py`，默认 dry-run；`--apply` 先完整校验、以 `0600` 排他保存并 fsync 原字节，再原子替换为旧版纯数字映射。对象值取 `floor`，报告丢失滞回的数量；拒绝非法配置、符号链接源和已有备份，目标写失败保留源文件及原始备份。工具不操作服务。README 明确“未转换不得启动旧网关”及数据库迁移仍需单独演练。
- **GREEN：** 定向保留参数与批量故障回归 2/2、降级工具 3/3 通过；360/768/1440px 浏览器均通过会话、状态、用量、保留值自动跟随、500 失败双输入恢复、CSRF 拒绝和退出。测试使用临时目录及合成账号，不触碰生产配置。
- **文档更正：** `docs/S1-01-加密备份恢复实施记录.md` 第 45 节明确撤回第 38 节不成立的门禁描述和对应独立 PASS 证据资格，不扩大为其他独立审查全部无效；S1-01 仍是排除且未通过的事项。
- **旧版实跑兼容：** 从 `HEAD` 取出的基线 `reserve.go` 与演练副本 SHA-256 同为 `a16c1700708a2d4c292245f43f89457a7685b43d1489ffa3c665f6f39c600af2`。实际编译该旧代码后，对象配置出现 `json: cannot unmarshal object into Go value of type float64`，两个账号均回落默认 100；转换后同一代码的 `reserveFor` 读到 21/30。备份与原文件 SHA-256 相同，证明原字节保留；这是调度配置解析演练，不是完整旧版服务回滚。
- **全量复验：** 锁定 CPython 3.11 环境执行 `scripts/verify.py python frontend compose browser` 退出 0，Python 262/262（92.638 秒）、总覆盖率 81%，`pip check`、旧 JS、基础/HTTPS/合成恢复 Compose 及三视口浏览器通过。宿主机 Go 1.26.5 执行 `go` 与 `race` 均退出 0，语句覆盖率均 80.2%；Gitleaks 扫描 2.74 MB，无泄漏发现。`scripts/verify.py images` 成功构建主栈与媒体验证镜像；主栈镜像内权限测试 25/25（42.369 秒）通过。未启动这些候选镜像为业务服务，未执行真实恢复栈或真实上游。
- **状态与剩余门禁：** `IN_PROGRESS`。完整全量复验已通过；同一累积候选的新一轮独立复审仍是提交前门禁。生产部署继续 FAIL：首次启动的数据库 `phase` 迁移未获授权，旧库升级及旧版回退未演练，S1-01 正式备份/恢复、生产 UAT、切换/回滚和监控安排均未完成。本轮未启动、停止或重启生产服务，未读取生产凭据，未操作生产数据库或容器。

### S1-05：独立工程复审与产品缺陷整改（2026-12-05）

- **上一轮独立结论：** `deleg_59a7eacf` 对固定树 `739ae7d14d4cc57f42920eafbdee350e60254639` 给出候选提交 **PASS**、生产部署 **FAIL**；确认批量一次锁/一次原子替换、三视口交互、回滚转换及第 45 节记录更正无新的工程提交阻断。该 PASS 只适用于已审查旧树，不自动沿用到本轮修改后的候选。
- **独立产品结论：** `deleg_823c1be2` 给出产品候选 **FAIL**、生产部署 **FAIL**，复现四个问题：360px 批量控件随 `thead` 隐藏且真实点击超时；批量保存未确认便发送写请求；移动端两个数字框没有可见 floor/trigger 标签；恢复文档缺少操作员可直接执行的合成 runbook。初始化、改密、会话、CSRF、单账号编辑/失败恢复、桌面批量成功/重试及旧配置转换分别实测通过。
- **整改：** 批量操作区移出表格和移动端隐藏的 `thead`，每行及批量输入均使用嵌套 `<label>` 提供持续可见的“触发消耗值/最低保留值”；批量写入先禁用按钮并 `await uiConfirm`，取消零请求，确认才提交，失败保留输入并在 `finally` 恢复按钮。合成夹具增加第二账号及 `set_reserve_all`，浏览器回归覆盖三视口双账号批量取消、确认、500 重试、清零确认、可见标签和页面级横向溢出。
- **测试证据：** 新用例整改前在 360px 以 `AssertionError: '' != '最低保留值'` 失败；整改后真实 Chromium 360/768/1440px 全通过。每个视口均断言取消后批量请求数为 0、确认后仅一次写入、500 后输入保留且按钮可重试、重试及清零成功，两个账号最终值一致；退出、CSRF、单账号自动跟随和失败恢复未回归。
- **全量门禁：** 锁定 CPython 3.11 环境执行 Python/前端/Compose/浏览器检查，262 项测试通过（93.138 秒）、总覆盖率 81%，`pip check`、旧 JS、三套 Compose 和三视口新增批量回归通过。初次续跑 Go 时 PATH 无工具链，显式指定后执行；旧 Go 1.26.5 的普通/竞态测试虽通过，但 Trivy 对主镜像报告标准库 12 个 HIGH，门禁失败。随后在 scratch 下载 Go 1.26.11，按 Go 官方 JSON 的 SHA-256 `9849f4e04ee35303714e34fbc3ac8ab44ea3e448a95aa182f91e3b9b79c710ec` 校验后重建；Go full/race 均通过、覆盖率均 80.1%，主镜像及媒体镜像 HIGH/CRITICAL 均为 0。Gitleaks 扫描 2.76 MB 无泄漏。最新主镜像 `sha256:bf0857abd7a799cee06774f4a1e60dea5c4a56b82b829221db6f0840d3dc84ee`、媒体镜像 `sha256:c475247e903e53b7763f6386278b175b92d5c5139924a6664d3bc89cce1d1025` 仅用于隔离验证，未部署。
- **固定树独立结论：** `6e6332799c9b5166cd9a211cf026e8a13ee158c3` 产品候选 **PASS**（`deleg_91ecb82e`），但工程候选提交 **FAIL**（`deleg_ff17103b`）。两轮均独立实跑三视口和固定镜像合成烟测；工程复审另复跑了 Python/Go、竞态和扫描。工程阻断仅在手册：把预置哨兵和空状态误述成账号、数据库、积分恢复，且原始成功标记与运行归属标签有误。产品 PASS 不抵消该阻断；两轮对生产部署均为 **FAIL**。
- **文档与回滚：** 新增并实跑 [`S1-01-合成恢复演练操作手册.md`](S1-01-合成恢复演练操作手册.md)，证据见 S1-01 实施记录第 46 节；不代表 S1-01 正式恢复通过。若撤回本轮，只撤销批量 UI/浏览器夹具与用例、runbook 及对应文档，不回退已验收的 Python/Go 修复；未提交、未部署、未操作生产。生产迁移、旧版完整回退、正式备份/恢复、UAT、切换/回滚和监控门禁继续保持未完成。

- **文档整改门禁：** 按实现收窄合成演练范围，并修正原始输出和双标签清理说明；本次仅修改 Markdown，不修改脚本、运行时代码或部署配置。S1 候选保持 `IN_PROGRESS`，修订树需重新验证和独立复审；不能沿用旧树的验收结论。

### S1-05：批量保留确认与实际写入一致（2026-12-05 本机验证）

- **依赖与独立裁决：** 隔离累积候选基于 `053bc11cabd0f4204cae9a2685454b440b72a2c8`。`deleg_5cdea389` 对该树判工程候选 PASS（两项手册阻断已关闭）、产品候选 FAIL、生产部署 FAIL。Chromium 在 360/768/1440px 均复现：输入最低保留 `0`、触发消耗 `28`，确认框显示“清零”，确认后 `/api/reserve/all` 实际把两个合成账号写为 `0/28`。
- **最小修复：** `app/static/index.html` 仅在两值均为 0 时提示“清零”；其他合法组合列出“所有账号”和两个实际写入值。保留 `trigger >= floor`、请求、保存格式及网关业务行为；调度仍以 `floor=0` 关闭积分保留，不因保存 `trigger=28` 而启用。
- **验证：** 锁定 CPython 3.11 环境执行 `scripts/verify.py browser`，原套件三视口通过；仅新增回归后，旧实现退出 1，断言记录了错误的“清零”文案。修复后 `scripts/verify.py frontend browser` 退出 0，旧 JS 和 360/768/1440px 全通过；每个视口断言混合值确认文案、确认前不写、确认后单次请求 `{"floor":0,"trigger":28}` 和两个账号的回读，保留取消零请求、500 后重试和 `0/0` 清零确认。原始日志位于隔离 scratch：`ccswitch-s1-batch-baseline.5ickLPsd.log`、`ccswitch-s1-batch-red.DxjVO2VS.log`、`ccswitch-s1-batch-green.4E9PK0pj.log`。
- **风险与回滚：** 状态 `IN_PROGRESS`。需以新固定树完整复验并取得独立工程、产品结论；不继承旧树 PASS。仅撤回相对 `053bc11c` 的这次前端、浏览器回归及对应记录差异即可恢复前一候选，不覆盖其他改动；无数据、配置或生产运行态变更。S1-01 正式备份和恢复仍为 `DEFERRED`，不计通过。

### S1-02：合成权限库迁移与回退证据补记（2026-12-05 本机验证）

- **依赖与验证：** 用旧版 `2980c0985522cd8ed7477af8e24b5af536a5427a` 创建合成权限库，候选 `053bc11cabd0f4204cae9a2685454b440b72a2c8` 只迁移一致性副本；新增 `phase`，保留用户、密码哈希和角色授权，旧会话失效，重新登录及只读限制正常。二次启动幂等；从迁移前副本用旧版重新验证登录和权限，旧源库字节不变。证据：隔离 scratch `ccswitchwb-s102-db-rehearsal.q3KX4FVR/` 的 `verification.log`、`S1-02-合成权限库迁移与回退验证.md`；权限定向回归 2/2 通过。
- **状态、风险与回滚：** 仅合成权限库验证通过，不等同真实旧库迁移、全栈旧版回退或生产可部署。S1 整体仍 `IN_PROGRESS`。生产回退须使用经独立验收的迁移前一致恢复点和对应版本；未经生产授权不操作运行服务或真实数据。

### S1-02/04/05/06：固定树全量复验、独立双审与里程碑提交（2026-12-05）

- **固定树与门禁：** 冻结固定树 `747df3d69e8b45cce5f90ba0535bec3ead4eeadf`（53 文件，+12374/−112，基线 `3276659`），9 项统一验证全绿：Python 262/262（覆盖率 81%）、旧 JS、基础/HTTPS/合成恢复 Compose（synthetic services=2、host_ports=0）、360/768/1440 三视口浏览器（含批量预留确认、混合值文案、500 回滚重试、CSRF、登出）、Go `full`+`race`（Go 1.26.11，覆盖率均 80.2%）、images（Trivy HIGH/CRITICAL 为 0）、secrets（Gitleaks 无泄漏）、dependencies。日志位于隔离 scratch `ccswitch-s1-fixedtree-747df3d/`。
- **独立工程结论：** `deleg_847537b3` 工程复审 **PASS**（零阻塞）：`git write-tree` 复现固定树一致；53 文件只读全审（核心 controller/permissions/media/probe、gateway-overlay 错误契约与重试预算、9 个备份/预留/磁盘脚本、129 个新增测试函数）；docs 各 S1 段落与实现逐条相符（reserve 旧版纯数字兼容映射 floor=trigger、单锁一次原子替换、凭据消除、媒体隔离钳制、S1-01 DEFERRED 未虚报）；17 个测试文件与 9 个新脚本合成边界干净（无生产端点、真实凭据或外部网络调用）；独立复跑 `verify.py python` exit 0。既有三项非阻断残余风险维持原判：`app/controller.py:132-140` 流读取与关闭双失败时异常覆盖、`/readyz` MemoryError 返回 500、非回环访问 `/readyz` 时组件状态信息暴露。
- **独立产品结论：** 同批 `deleg_847537b3` 产品复审 **PASS**（零阻塞）：自起合成 fixture（127.0.0.1:40497）真实 Chromium 走查，18 张截图存隔离 scratch `ccswitchwb-s106-product-evidence/`。三视口无水平溢出；批量弹窗实测：取消零 POST、确认单次 `/api/reserve/all` + toast + 行刷新、混合值 (0,28) 复述文案不再误报「清零」（上一轮修复生效）、0/0 清零语义、默认焦点在「确定」；行级保存/自动跟随/500 回滚重试、CSRF 400、登出 401 均通过。非阻断建议：弹窗补一句「一经确认立即生效、不会自动恢复」；权限差异视图 fixture 仅 admin 未实测（静态核实 `app/static/index.html` 三处门控）。
- **提交：** 门禁满足后以单里程碑提交 `23f71f3`（"S1-02/04/05/06: credential hardening, error contract, media isolation with reserves, log disk governance"）落库。
- **状态与剩余门禁：** S1-02/04/05/06 代码完成并提交；生产部署门禁继续未授权：S1-01 正式备份、离线副本写入与真实恢复仍 DEFERRED 未验收，S1-02/03/05/06 的真实部署兼容、真实上游、UAT、切换/回滚与监控均未完成。本轮未启动、停止或重启生产服务，未读取生产凭据，未操作生产数据库或容器。
- **回滚：** 撤销本轮仅需 `git revert 23f71f3`（或 reset 回 `3276659`）恢复前一基线；无数据、配置或生产运行态变更。

### S2-01：usage 快照服务提取（2026-12-05，隔离工作树）

- **行为测试先行：** 在 `scripts/test_console.py` 新增 4 条兼容断言，拆分前对未修改 `controller.py` 先跑绿（全量 42/42 OK）：WB_USAGE_SNAPSHOT 显式指定后只读该文件、首选快照损坏时不回落旧版快照；显式路径缺失与损坏的提示可区分；ETL 超时分支保留旧快照/旧看板、清理临时目录并释放锁；ETL 汇总与候选快照请求数不一致时整批拒绝（旧数据不动、`[usage]` stderr 保留原因、锁释放）。
- **提取内容：** 新建 `app/services/usage.py`（`UsageService`：构造期接收 ROOT/WEB_DATA/private_read，快照读取回退链、非阻塞刷新锁、ETL 子进程编排、候选快照校验 + 历史守卫 + `os.replace` 原子发布、超时/OSError/ValueError 分支文案与 stderr 日志，逐行等价迁移）；`controller.py` 删除 usage 实现块（净 −76 行），保留 `usage_snapshot()`/`usage_refresh()` 公共委托入口及 `usage_path`/`dashboard_path`/`_usage_lock` 兼容别名（测试与外部脚本原访问面不变）；调用方 `console_routes.py`、`permissions.py`、`test_permissions.py`、`browser_fixture.py` 均未修改。
- **验证：** 迁移后同一 4 条断言 OK、全量 `test_console.py` 42/42 OK；统一门禁 `scripts/verify.py python` 退出 0：`pip check` 通过，266 项测试（90.5 秒）全过，总覆盖率 82%，其中 `app/services/usage.py` 98%、`controller.py` 80%。
- **提交：** 门禁满足后单里程碑提交 `3967bd2`（"S2-01: extract usage snapshot service from controller with behavior parity tests"），不 push。
- **状态、剩余门禁与回滚：** S2-01 其余服务拆分（gateway/accounts/media 等）未开始；本轮候选未做独立工程/产品复审；生产部署门禁维持原状（未授权、未部署）。撤销本轮仅需 `git revert 3967bd2`（恢复 `9a604f3`）；无数据、配置或生产运行态变更。

### S2-01：Gateway 生命周期提取（2026-12-05，隔离工作树）

- **范围与兼容：** 在 `refactor/s2-01-controller-services` 以 `2036da1` 为基线。`app/services/gateway.py` 接管版本探测、启动、监护退避、关闭和子进程回收；`controller.Gateway()` 保留无参构造与原调用面。配置、环境和子进程模块仍在使用时取值；一次性保留签到计划标记的消费顺序不变。不改 Go 网关、路由、部署配置或数据格式。
- **刻画与复核：** 拆分前先通过 3 项 Gateway 刻画（标记只消费一次、活进程不重启、终止超时后强杀并回收）。首轮独立复核 `deleg_c6a531d0` 发现整体替换 `controller.subprocess` 时首版候选会绕过替换对象；补测覆盖版本探测、`Popen` 和 `TimeoutExpired`，旧基线通过、首版候选 3 个子断言失败、修复后通过。最终同组控制台用例在旧基线和候选均 46/46。二次独立复核 `deleg_9ca38a3a` 绑定最终三文件 Git blob，4/4 契约测试通过，无真实网关进程启动、无未解决发现。
- **门禁证据：** 最终候选 `scripts/verify.py python frontend compose browser` 退出 0：Python 270/270、总覆盖率 82%（`app/services/gateway.py` 88%）、旧版 JS 语法、基础/HTTPS/合成恢复 Compose 和 Chrome 360/768/1440 px 均通过。隔离 scratch `ccswitchwb-s201-gateway-parity.HPv4emBI/` 留存 `baseline.log`、`first-candidate.log`、`fixed-candidate.log`、`verified-exit.log`。首轮最终候选的外围日志筛查曾把合成网络夹具的 traceback 当成门禁失败；复验单独记录验证命令退出码，不以筛查脚本代替门禁。
- **执行记录：** 首次提取由 WorkBuddy CLI 只读给出方案，Hermes 写入候选，偏离本文件约定的实现分工。复核修正由 WorkBuddy CLI 在干净的临时快照中完成，Hermes 核对差异、移植并验收。后续子项须由 CLI 执行实际代码改动，不能用只读方案代替。
- **状态、风险与回滚：** Gateway 子项代码提交 `ea6f5d7`，未推送；主工作树状态、工作差异及暂存差异指纹未变。未重新构建候选镜像或验证真实 Go 网关启动/上游；未操作生产服务、配置或数据。撤销本子项用 `git revert ea6f5d7`，保留 usage 迁移；无需数据或配置回滚。S2-01 仍进行中，接续 accounts 刻画和提取，随后处理 media。

### S2-01 合入 main 与生产功能移植（2026-12-05，主会话执行）

- **合并：** merge `211d953`（--no-ff；console_routes/controller/index 三处冲突取分支重构版）。合并前全量备份分支 `backup/pre-s2-01-dirty-20261205`；已部署生产的「凭据到期/在线状态/继续扫码」原样代码先行提交 `21f660b` 保溯源。
- **移植：** `b10139a` 把生产功能移植到重构后分层——`controller.py` summary 新增 `credentialExpireAt`/`credExpiry`/`liveness`/`nickname`；`add_account` 支持 `file` 参数（离线账号继续扫码写回原文件）；`console_routes.py` `/api/accounts` 透传 file；`index.html` 登录态至列（≤3 天黄/过期红）、在线状态圆点（online/offline/unknown，网关 10 分钟周期凭据探测）、继续扫码确认流、微信昵称徽章、credExpiry 横幅。`/api/reserve/all` 保持分支版校验（floor 必填，与 `_reserve_rule` 语义一致；前端始终同传两值，无可见差异）。
- **验证：** Go targeted + linux/amd64 构建 OK（growth.go/liveness.go/growth.patch 合并态首次同编译）；隔离 venv `verify.py python frontend compose` 退出 0：Python 270/270、覆盖率 82%、旧 JS 语法、基础/HTTPS/合成恢复 Compose 全过。
- **环境状态：** 生产 18080 冻结未动（部署待用户授权）；演示 28180 运行中；QA 28080 未动。cron 已重建（每 2h 自动推进，额度门控 EXHAUSTED/UNKNOWN 即停）。
- **回滚：** `git revert b10139a` 撤移植；`git revert -m 1 211d953` 撤合并。

### S3-01：Vue Web PoC（2026-12-05，隔离工作树 `refactor/s3-01-web`）

- **范围与落点：** 新建 pnpm 工作区 `frontend/`（`apps/web` = `@wbcc/web`）：Vue 3.5.47 + TypeScript 5.9.3 + Vite 8.4.1 + Vue Router 5.6.1 + TDesign Vue Next 1.21.0（深色 `theme-mode="dark"`，品牌/语义色对齐旧入口 GitHub dark 色板）。两页：状态（账号池 KPI + 账号表/窄屏卡片）、用量（KPI + 看板 iframe + 带 CSRF 的刷新）。版本全部精确锁定并提交 `pnpm-lock.yaml`；`vue-tsc` 取 3.3.14（3.4.0 当日发布，未过供应链冷静期）。Pinia 未引入（无跨页状态，按规划需要时再加）。
- **服务端零新增端点：** `app/permissions.py` 把旧入口的鉴权/CSRF 注入抽成 `console_guard()`/`render_console()`，新增旁路入口 `/v2/`（登录 + status 权限 + `meta[name=wb-csrf]` 注入，与旧入口 `/` 完全同一套约定）与 `/v2/assets/<file>`（同权限，`send_from_directory` 防穿越）。先鉴权再检查产物，未登录一律 302 回登录页且 `next=/v2/`；产物缺失时给带构建命令的 404。前端写请求复用 `X-CSRFToken` 头、按 `/api/summary` 注入的 `permissions` 隐藏刷新按钮，服务端仍对只读角色 POST 返回 403。
- **构建与镜像：** `vite.config.ts` 的 `outDir` 直接指向仓库 `app/static/dist/`（gitignore，不入库），宿主机与镜像内同一相对位置，`Dockerfile`/`Dockerfile.verify` 零改动、镜像内无 node。PoC 阶段为可选产物：未构建时镜像照常可用，仅 `/v2/` 返回 404 提示；部署脚本 `deploy_workbuddy_ccswitch.py` 未改（S3-02 转正时再接入 node/pnpm）。hash 路由（`/v2/#/status`、`#/usage`），页面静态导入成单 chunk，避免会话过期时懒加载拿到登录页 HTML。
- **门禁接线：** `scripts/verify.py`：`frontend` 改为 install（`--frozen-lockfile --prefer-offline`）+ typecheck + build；`browser` 与 `images` 在产物缺失时先补构建；工具缺失给可操作提示（`require()`）。CI `verify.yml` 的 console 与 images 两个 job 加 node 22 + pnpm 12.15.0（CI 本身未在本机验证）。`.gitignore` 加 `/frontend/**/node_modules/`、`/app/static/dist/`；`.dockerignore` 加 `**/node_modules`。`README.md` 与 `frontend/README.md` 记录 `/v2/` 预览与构建步骤。
- **测试证据：** Python 新增 `test_v2_console_shares_login_csrf_and_permission_gates_with_legacy_entry`（302/next、令牌注入、无令牌 400、带令牌 200、穿越 404、只读 403、缺产物 404 提示）与 4 条 verify 门禁测试；Playwright E2E 新增 `/v2/` 360/768/1440 px 三段（每段覆盖：登录回跳、状态、用量、CSRF 头与 200、无令牌 400、退出、只读角色按钮不渲染 + 403），fixture 增 `usage_refresh` 与 `viewer` 只读账号。统一门禁 `verify.py python frontend compose browser` 退出 0：Python 275/275、覆盖率 82%（`app/permissions.py` 93%）、vue-tsc + vite build、Compose 语法、Chrome 旧入口与新入口各 3 个宽度全过。
- **离线构建证据：** 源码复制到无 `node_modules` 的 scratch，在 `bwrap --unshare-net`（仅 loopback，`registry.npmjs.org` 解析失败）内执行 `pnpm install --frozen-lockfile --offline && pnpm run typecheck && pnpm run build`：133 个包全部复用本机 store（downloaded 0），产物三个文件 sha256 与门禁构建逐字节一致。产物体积：JS 667.17 kB（gzip 194.74 kB）、CSS 179.23 kB（gzip 21.15 kB）。
- **修复记录：** 首轮 E2E 暴露前端对缺失 `credExpiry` 不容错（fixture 不含该字段即整页白屏），改为可选链并把类型标为可选——前端必须对 summary 缺失字段容错；新测试曾因 `send_from_directory` 句柄未关闭的 `ResourceWarning` 串扰进程内 restore 用例，改为 `with` 关闭。
- **决策与取舍：** 登录复用 Flask-AppBuilder 服务端登录表单（S1-02 已加固：随机初始密码、8 小时绝对会话、改密失效旧会话），SPA 内原生登录表单待 S2-02 JSON 登录契约随 Tauri（S3-03）落地。产物提交策略选「宿主机构建 + 不入库」而非提交 dist（避免 review 噪音），与 Go 网关二进制先在宿主机构建的既有流程一致。API 类型暂为手写最小描述，S2-02 由 openapi 生成替换。`after_request` 对全部响应强制 `no-store`，带哈希的 `/v2/assets/*` 也因此每次重拉（~216 kB gzip），PoC 可接受，S3-02 评估对 `assets/` 放开缓存。
- **状态、剩余门禁与回滚：** 候选在工作树分支 `refactor/s3-01-web`，未合入 main、未 push；生产 18080 冻结、演示 28180/QA 28080 未动；本轮未操作生产配置或数据。未完成：独立工程/产品复审、真实上游环境下的 `/v2/` 对照（规划要求旧入口保留至对照通过）、CI 工作流实跑、Tauri/uni-app 产物。撤销只需丢弃该分支或 `git revert` 对应提交；无数据或配置回滚。

### S3-01：合入 main 并部署当前 18080 项目（2026-12-06，用户明确授权）

- **提交与构建边界：** S3-01 提交 `5849be7`，以 merge `5de4a73` 合入 main，不 push。主工作树已有未提交 `app/controller.py` 和未跟踪 `app/services/accounts.py`；合并前后两者差异/文件 SHA-256 完全一致，未提交、未纳入部署镜像。镜像从干净的 S3-01 工作树构建，避免携带进行中的 accounts 拆分。
- **部署前新鲜门禁：** `verify.py python frontend compose` 退出 0，Python 275/275、总覆盖率 82%，`pip check`、vue-tsc、Vite、旧 JS 与 Compose 通过；`verify.py browser` 退出 0，旧入口和 `/v2/` 的 360/768/1440px 真实 Chromium 流程通过，含登录回跳、状态、用量、CSRF、RBAC、登出；`verify.py images secrets` 退出 0，主栈/媒体验证镜像构建成功，Gitleaks 扫描 3.74 MB 无发现。首次 images 调用仅因 Go 未在 PATH 中失败，显式指定本机 Go 后完整重跑成功，不记为产品缺陷。
- **镜像与回滚点：** 原 `workbuddy-hermes-stack:local`（`sha256:3f8ea7ce43d3fa2657f2646e2fcf0ab02424e39e541a0b10c1e71e8ae295ef81`）另存为 `workbuddy-hermes-stack:pre-s3-01-20261206`。新镜像为 `sha256:f5a7f13873deecdff865c233712e168a7e36b608835454b44fe44be0879f1376`；镜像内实际断言 `/v2/assets/`、旧 `index.html` 均存在。需要撤回镜像时，将回滚标签重新标为 `workbuddy-hermes-stack:local`，再仅重建 `workbuddy-hermes`；不得重建 wb2api 或清空数据卷。
- **实际部署：** 在主项目执行 `docker compose up -d --no-deps --force-recreate workbuddy-hermes`，只替换主容器。复验三个 bind mount 的源/目标与读写属性和部署前完全一致，`data/gateway`、`data/web` 及只读 wb2api 配置均保留；`wb2api-panel` 自 2026-12-04 持续运行且 healthy，未被重建。宿主端口仍为 18080/8317/8318。
- **生产核验：** 新主容器 healthy；`GET /readyz=200`、网关 `GET :8317/health=200`、`/login/=200`、匿名 `/api/summary=401`、匿名 `/v2/assets/...=302`、匿名 `/` 与 `/v2/` 均 302 到登录页，`/panel/` 仍 302 到登录页。启动日志抽样 300 行无 Traceback/CRITICAL/FATAL，无 `/v2/` 404。容器内 `permissions.py` 与已验证工作树 SHA-256 相同，dist 仅含预期哈希 JS/CSS。
- **认证状态与限制：** 生产权限库只读查询为 `phase=legacy`、用户 1 个；新版 S1-02 检测到历史初始密码，故首次登录必须先改密，旧的 `/v2/` `next` 回跳会被该安全门禁暂时拦截。改密并重新登录后再打开 `/v2/`，不降低该门禁来追求跳转便利。自动化浏览器没有用户现有登录态，未索取或填写密码，故真实登录后的生产页面/UAT 尚未核验；合成登录态 E2E 已通过，不能替代用户实测。
- **累积部署与剩余风险：** 本镜像来自当前 main 累积代码，S1-02..06 和已合入 S2-01 运行时代码也随本次上线，但仅做上述生产烟测，不据此把这些任务标为完整生产验收 DONE。S1-01 正式备份/恢复仍 DEFERRED。本次初始化把权限状态从既有可用状态推进为 `legacy` 密码轮换门禁；虽然旧镜像已保留，完整旧镜像 + 旧权限状态回退未演练，不能宣称无数据回滚。真实上游推理、MCP、用量写操作和旧/新页面数据对照仍需后续验收。
- **接续：** 用户完成改密后进行旧 `/` 与新 `/v2/` 的真实数据对照和 UAT；旧入口保持默认，S3-02 默认入口替换、Tauri 和 uni-app 均不在本次部署范围。

### S2-01：accounts 服务提取（2026-12-06，主工作树）

- **范围与落点：** 新建 `app/services/accounts.py`（228 行）：`LoginSession` 与 `AccountService`（next_filename、_prune_sessions、add_account、_pump、_stop_login、_session_view、get_session、cancel_session、remove_account、set_account_pool、account_auto_checkin_enabled、set_account_auto_checkin 共 12 个 per-account 方法）。依赖经构造注入并在调用时解析：`settings` 为 callable（AccountSettings frozen dataclass：root/binary/login_timeout/filename_re/url_re/account_auto_checkin_suffix），subprocess/threading/secrets 以模块 callable 注入，atomic_write/private_read/marker_of/pool_of 对应原模块函数；`ACCOUNT_AUTO_CHECKIN_SUFFIX` 常量移入服务并 re-import 回 controller 保持模块级可用（测试 patch 缝保留）。`controller.py` 删除迁出代码，保留 12 个单行委托 + `sessions`/`_sessions_lock`/`_login_lock` 兼容别名（与 AccountService 共享同一 dict/RLock/Lock）。全局旗标 `auto_checkin_enabled`/`set_auto_checkin`/`manual_checkin`/`checkin_all` 与 `Controller.status()` 逐字节未改写。实际代码改动由 codex exec（`--sandbox danger-full-access -c mcp_servers={}`）执行。
- **行为测试先行：** 5 个刻画测试（继续扫码复用既有文件、停用凭据、登录中禁移池、超时会话、文件名跳过停用/checkin-only）作为验收标尺；拆分前基线 console+permissions 76 项全绿。
- **独立复核：** delegate_task（sa-0-0dd232d8）blob 绑定对照（基线 controller blob 012f79e3 vs 工作树 3597bbdd / accounts b76261d7）：12 方法与 `LoginSession` 在约定改写下 AST 逐一等价；注入缝全部映射、别名共享同一对象、下游导入方（permissions/console_routes/boot/selftest）所需名字完整、无 `self._` 泄漏、无循环导入。复核唯一语义发现：委托 `account_auto_checkin_enabled` 的 `default` 被放宽为可选（基线必填），主流程已恢复必填签名（全仓唯一调用点 controller.py:640 显式传参，放宽本身行为不可观察），达成 100% 签名等价。
- **验证证据：** 冻结套件 test_console+test_permissions+test_health = 51+26+10 = 87 项 OK（46.1s，签名修正后复跑）；`verify.py python frontend compose` 退出 0（vue-tsc + Vite build、compose 合成恢复通过），签名修正后 `verify.py python` 复跑退出 0（总覆盖率 83%）；`build_gateway.py --go /home/sducks/Applications/go/bin/go --test-suite targeted` 退出 0。browser 门禁按约定本轮跳过（由固定树复验覆盖）。额度门控本轮输出正常。
- **状态、剩余门禁与回滚：** 已提交 `209f2b9`（2 files changed，+262/−152），不 push。生产 18080 冻结未动（未部署/未重启/未改配置或数据），演示 28180、QA 28080、s1-preview 未动；S3-01 部署镜像不含本轮改动（其记录已确认合并前后 accounts 工作树 SHA-256 一致且未纳入镜像）。撤销仅需 `git revert 209f2b9`；无数据或配置回滚。接续点：media 服务拆分（S2-01 剩余），参考本轮与 usage/gateway 两节流程。

### S2-01：media 服务拆分刻画与测试准备（2026-12-06，主工作树）

- **额度状态：** 门控脚本输出正常（sched=5451，elig=14，total=5451）。
- **范围与结果：** 本轮只推进 media 拆分的刻画/测试准备，生产代码零改动。`scripts/test_media_isolation.py` 新增 2 条兼容断言并在未修改的 controller 基线上跑绿：`test_close_media_response_releases_gate_despite_double_close_failure`（response/conn 关闭双双失败时闸门仍恰好释放一次，守卫嵌套 finally 清理语义）与 `test_mcp_falls_back_to_server_key_when_forward_auth_is_empty`（空 Authorization 转发值被丢弃并回退 WB2API_CONFIG 服务端密钥、其余头照常透传）。提交 `ed4229d`（"test(media): 刻画闸门清理与鉴权回退行为（media 拆分前基线）"），沿 accounts 拆分前基线提交先例（`6e65521`）。
- **实现受阻记录：** 实际提取按约定先派 codex exec（`--sandbox danger-full-access -c mcp_servers={}`），CLI 返回独立额度限制（"You've hit your usage limit… try again at 1:55 PM"（CST）），未开始任何改动、工作树无残留；备选 wb（claude CLI 2.1.296）实测未登录（`loggedIn:false`），不在无授权下改用其他执行者。按「CLI 额度异常时本轮只做刻画与测试准备，不留半成品」收束。
- **勘察与委托准备：** 实现前的缝勘察与委托 prompt 已固化（scratch `ccswitchwb-media-split-prompt.md`）：media 符号在 controller.py 的行号（常量 L59-65、MediaReadWatch L68、MediaResponseBody L112、close_media_response L151、media_mcp_inflight_limit L165、media_mcp_gate L176、三方法 L497-616）；外部调用方 permissions.py / health.py:143 / console_routes.py:11；必须保持的测试缝：`ctrl.http` 整模块替换、`ctrl.MEDIA_MCP_TIMEOUT/MEDIA_MCP_POLL_SECONDS` patch（Media 子类 lambda 调用时解析）、`ctrl._MCP_GATE=None`、`ctrl.MediaResponseBody/close_media_response/MediaReadWatch` 模块级名、`console.media_*` 签名不变。方案沿用 accounts 模式（services/media.py + 无参 Media 子类 + callable 注入）。
- **门禁证据：** 拆分前基线四套件全绿：test_media_isolation 19 OK（含新增 2 条）、test_console 51 OK、test_permissions 26 OK、test_health 10 OK；`verify.py python frontend compose` 退出 0（vue-tsc + Vite build、合成恢复 Compose 通过）；`build_gateway.py --go /home/sducks/Applications/go/bin/go --test-suite targeted` 退出 0（Go 未改动，例行验证）。browser 门禁按约定本轮跳过。
- **状态、风险与回滚：** 生产 18080 冻结未动（未部署/未重启/未改配置或数据），演示 28180、QA 28080、s1-preview 未动。撤销本轮仅需 `git revert ed4229d`；无数据或配置回滚。接续点：codex 额度恢复（2026-12-06 13:55 CST）后，以已固化 prompt 派发 codex exec 执行 `app/services/media.py` 提取（Controller 单行委托 + 兼容别名），随后走独立复核 → 门禁 → 提交流程。

### Phase 7：Tauri 桌面端脚手架复核、修复与提交（2026-12-07，主工作树）

- **额度状态：** 门控脚本输出正常（sched=5451，elig=14，total=5451）。
- **范围与结果：** 执行上轮（2026-12-07 07:17 终止记录）接续点——核对桌面端/跨平台半成品（Phase 7）完整性、过门禁后提交。半成品核对发现并修复两处缺陷：① `tauri.conf.json` 的 `build.frontendDist` 误为 `../../web/dist`，按 workspace 实际布局修正为 `../../../web/dist`（从 `src-tauri/` 到 `frontend/apps/web/dist` 需三级向上）；② `bundle.icon` 引用的 `icons/icon.png` 缺失（会导致 Tauri 构建失败），补生成 512×512 PNG 并将 icon 数组收敛为该单文件。新增 `src-tauri/.gitignore`（忽略 `target/` 构建产物约 1.1GB 与自动再生的 `gen/schemas`），Cargo.lock 按 Tauri app 惯例入库。
- **验证证据：** venv 按 `requirements-verify.lock` 重建（uv venv + uv pip install，pip check 无冲突）；`verify.py python frontend compose` 退出 0（Python 三套件、vue-tsc + Vite build 产出 dist/index.html 与 assets/、compose 合成隔离恢复通过）；`cargo check` 退出 0（wbcc-desktop v0.1.0 可编译）；`build_gateway.py --go /home/sducks/Applications/go/bin/go --test-suite targeted` 退出 0（Go 零改动例行验证，网关二进制构建成功）。browser 门禁按约定本轮跳过（由固定树复验覆盖）。
- **限制说明：** 本轮仅到 `cargo check` 级验证；未执行桌面端打包（`tauri build` release 编译耗时且需 webkit2gtk-4.1 等系统库），Linux deb/AppImage 与 macOS/Windows 三端均未构建，不声称跨平台已通过；桌面端运行时行为（加载 `/v2/` 同源页面）待打包产物后人工验收。前端 JS bundle 1.31MB（gzip 约 411KB，含 ECharts），按需引入/代码分割留给性能阶段。
- **状态、风险与回滚：** 已提交 `5e16941`（12 files changed，+4550：方案文档、desktop 脚手架、pnpm-lock.yaml +129 行 desktop CLI 依赖），不 push。生产 18080 冻结未动（未部署/未重启/未改配置或数据），演示 28180、QA 28080、s1-preview 未动；本轮无任何生产/演示/QA 数据或配置变更。撤销仅需 `git revert 5e16941`。
- **接续点：** 新 Goal 主线按 9 阶段清单继续未完成阶段（性能优化、测试验收、文档治理）；S2-01 media 服务提取在 codex 额度恢复后按已固化 prompt（scratch `ccswitchwb-media-split-prompt.md`）执行提取 → 独立复核 → 门禁 → 提交。

## 终止说明

（额度耗尽时在此追加收尾记录：最后一轮任务、未完成事项、恢复后的接续点。）

- **2026-12-06 14:36 CST｜S2-01 `BLOCKED`（本轮）**：额度门控返回 `EXHAUSTED sched=0`，按约定仅留痕，不改代码、不运行门禁、不操作部署环境。恢复后从隔离分支 `refactor/s2-01-media` 的候选 `78e92cd` 接续：先核对与 `main` 的基线和差异，再独立复核并运行门禁；候选尚未合入 `main`。
- **2026-12-06 15:52 CST｜额度门控 `EXHAUSTED sched=0`**：按约定本轮终止，不推进任何任务、不改代码、不运行门禁、不操作生产/演示/QA 环境。接续点不变：S2-01 media，隔离分支 `refactor/s2-01-media` 候选 `78e92cd` 尚未合入 `main`；额度恢复后先核对基线与差异，再独立复核 → 门禁 → 提交。
- **2026-12-06 17:54 CST｜额度门控 `EXHAUSTED sched=0`**：按约定本轮终止，不推进任何任务、不改代码、不运行门禁、不操作生产/演示/QA 环境。接续点不变：S2-01 media，隔离分支 `refactor/s2-01-media` 候选 `78e92cd` 尚未合入 `main`；额度恢复后先核对基线与差异，再独立复核 → 门禁 → 提交。

- **2026-12-06 18:01 CST｜用户交互提交新 Goal（前端架构升级与现代化 UI 重构），额度门控 `EXHAUSTED sched=0`**：按约定本轮不推进任何任务、不改代码、不运行门禁、不操作生产/演示/QA。新 Goal 含 9 阶段（现状审计→UI 规范→页面规划→公共组件→前后端治理→跨平台→性能→测试验收→文档治理），指定 Vue 3 + TS + Vite + Naive UI + Pinia + Vue Router + Tauri 2 + ECharts + CSS Variables/Design Tokens，保留 Go + Python 后端与 Docker。执行器盘点：codex 已装但额度耗尽、claude 未登录（`loggedIn:false`）；按分工约定实现须委派 WorkBuddy CLI，当前无可用实现执行器。**待裁决架构冲突**：新 Goal 的 Naive UI/Pinia/ECharts/Tauri 2 与已批准 S3-02 方案（`frontend/apps/web` 移除 TDesign 后改用原生 HTML 控件 + CSS Grid/容器查询、明确不引入另一套大型组件库）直接矛盾；依 Goal 自身"不得为换 UI 库推翻现有业务架构、优先复用现有工程"原则，默认以 S3-02 为准，除非用户明确以 Naive UI 覆盖。接续点：额度恢复 + 技术栈裁决后，自 Phase 1 现状审计起（输出 `docs/frontend/前端现状审计报告.md`）逐里程碑推进。撤销本条仅删除本段，无代码/数据/配置变更。

- **2026-12-06 18:45 CST｜用户裁决落地 + Phase 1 完成**：用户回复「1,新 goal 2,授权直接改」。据此明确两项决定并生效：（1）以新 Goal 为唯一主线，**Naive UI 覆盖**已批 S3-02 的"原生 HTML 控件、不引入另一套组件库"方案；同时保留"不推翻现有业务架构、优先复用现有工程"约束——`api/client.ts`、`api/types.ts`、`format.ts`、`router.ts` 的 hash 路由与静态导入策略原样保留。（2）用户明确授权直接改代码，作为进度文档"编程实现一律委托 WorkBuddy CLI"分工约定的**用户授权例外**（codex 额度 `EXHAUSTED sched=0`、claude `loggedIn:false`），不视为全局规则变更。
- **Phase 1 交付**：新增 `docs/frontend/前端现状审计报告.md`（基于逐文件实读 + `git` + 本机工具链 + npm registry 实测）。关键发现：①当前前端仍是 S3-01 的 TDesign PoC（`tdesign-vue-next@1.21.0` + `TDesignResolver` + 8 个 `T*` 组件），S3-02 方案从未写入代码；②线上两套入口并存（旧 `/` 97 KB 手写页、新 `/v2/` 构建产物）；③状态管理为模块级 reactive 单例，是引入 Pinia 的天然接缝；④后端已暴露约 25 个 API，前端仅覆盖 2 页；⑤新 Goal 依赖全兼容（naive-ui 2.45.3 / pinia 4.1.0 / echarts 6.1.0 + vue-echarts 8.3.2 / Tauri 2.13.0 / Rust 1.98.1），无需降级 Vue/TS/Vite；⑥仓库无任何 Tauri 配置，桌面端需从零建立。
- **边界与验证**：本轮零源码改动，未操作生产 18080 / 演示 28180 / QA 28080，未改配置与数据，未 push。接续点：Phase 2「UI 规范与 Design Tokens」，以报告 §8 版本矩阵与 §9 差距矩阵为输入。
- **2026-12-06 19:55 CST｜额度门控 `EXHAUSTED sched=0`**：按约定本轮终止，不推进任何任务、不改代码、不运行门禁、不操作生产 18080 / 演示 28180 / QA 28080，未 push。接续点不变：新 Goal 主线 Phase 2「UI 规范与 Design Tokens」，以 `docs/frontend/前端现状审计报告.md` §8 版本矩阵与 §9 差距矩阵为输入；额度恢复后按用户已授权的「直接改代码」例外继续推进。

- **2026-12-07 07:17 CST｜额度门控 `EXHAUSTED sched=0`**：按约定本轮终止，不推进任何任务、不改代码、不运行门禁、不操作生产 18080 / 演示 28180 / QA 28080，未 push。工作树存在三项非本轮产生的未提交改动：`frontend/pnpm-lock.yaml`（Tauri desktop CLI 依赖增量，M）、`docs/frontend/桌面端与跨平台方案.md`（新增）、`frontend/apps/desktop/`（Tauri 桌面端脚手架，新增）；三者未经门禁验证、非本轮产物，本轮不提交、不删除，保持原样交接（不强行赶工）。接续点：额度恢复后先核对上述桌面端/跨平台半成品（Phase 7）是否完整并过门禁，再决定提交或回滚；新 Goal 主线其余阶段按用户已授权的「直接改代码」例外继续推进。本轮唯一改动=本行收尾记录，已单独提交。

