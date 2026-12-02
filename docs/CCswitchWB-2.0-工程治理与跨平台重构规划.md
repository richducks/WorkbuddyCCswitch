# CCswitchWB 2.0 工程治理与跨平台重构规划

日期：2026-12-02；状态：待 Hermes 实施，非完成报告。

## 1. 长期目标与边界

将 WorkBuddyCCswitch 演进为个人 AI 基础设施控制中心（Personal AI Control Plane）。保持已有账号、授权、积分、签到、模型接入、用量账本、媒体服务及 Docker 部署兼容，改善稳定性、安全、可维护性及观测能力。建立独立于客户端的版本化 API，逐步覆盖 Web、Windows、Linux、macOS、Android、iOS、微信及抖音小程序。共享接口契约和业务规则，而非强求全部 UI 复用。

Hermes 负责 Agent 执行，Codex 负责编程，CC Switch 负责客户端配置切换，本项目负责模型服务管理、监控、数据分析和运维。不重造聊天平台、模型训练或通用 Agent；不绕过第三方授权、额度及平台条款；不为采用新框架而重写已验证的业务。

## 2. 审查基线

实际仓库：/home/sducks/Documents/hermes/VibeCoding/项目文档/CCswitchWB/WorkbuddyCCswitch

2026-12-02 已观察，实施前复核：

| 项目 | 基线 |
| --- | --- |
| 技术栈 | Go 网关（上游 v1.14.47）、Python Flask/Waitress、Vue、SQLite、Docker Compose |
| Git | main 领先 origin/main 7 提交；23 个跟踪文件有修改，4 项未跟踪；新增1155行、删除169行 |
| 代码 | app/controller.py 948行；app/static/index.html 1593行；scripts/usage_etl/usage_charts.py 985行 |
| 网关 | scripts/build_gateway.py 固定上游提交，应用10个补丁，筛选 Go 测试 |
| 离线测试 | selftest 零失败，通知11、提供商4、控制台33、推理探测6、ETL6，共60项通过 |
| 未验证 | 权限测试缺 Flask；完整 Go 测试、真实推理、恢复演练、E2E 未执行 |
| 部署 | 主栈及媒体栈均 healthy；当时18080/8317/8318/7863为回环绑定 |
| 安全 | 实际配置及凭据未被当前 Git 索引跟踪；未审计历史泄漏 |

证据位置：
- app/permissions.py:96-159、187-204、236-238：固定初始密码、密码长度与仅进程级健康检查。
- app/boot.py:87-91、app/controller.py:423-484：16线程、媒体代理整体读取响应、MCP 900秒超时，长任务竞争和流式转发风险需实测。
- app/controller.py:611-660：ETL 分别替换 JSON/HTML，单文件原子不等于跨文件事务。
- app/boot.py:37-52：启动时裁剪日志，持续运行增长需验证。
- scripts/backup-current.sh：未发现完整媒体数据备份。
- gateway-overlay/chat-stream-retry.patch：保留首有效数据前有限重试策略。
- docs/behavior-analytics/指标字典.md、2026-12-01-P5-P3提案.md：保留既有数据口径及待决策事项。

## 3. 跨平台架构 ADR-001（建议选型，PoC 后确认）

| 技术 | Web | Win/Linux/macOS | Android/iOS | 微信/抖音小程序 |
| --- | --- | --- | --- | --- |
| Vue 3 + Vite + Tauri 2 | Vue 独立构建 | Tauri | Tauri，需 SDK 和适配 | 无直接目标 |
| uni-app Vue 3 | 支持 | 需要额外桌面壳 | 支持 | 支持，需适配审核 |
| Flutter | 支持 | 支持 | 支持 | 非官方标准目标 |
| Electron | 共享 Web 前端 | 支持 | 非标准目标 | 不支持 |
| 响应式 Web/PWA | 支持 | 浏览器 | 浏览器 | 不等同原生小程序 |

主方案：Vue 3 + TypeScript + Vite + Vue Router；有跨页状态需求再引入 Pinia。桌面和移动采用 Tauri 2，微信/抖音使用 uni-app Vue 3 独立 UI。移动若遇关键插件不兼容再评估 uni-app。保留 Go/Python 后端与 Docker。图表复用数据模型，不强行复用 DOM 渲染器。锁定版本前验证插件、许可证和工具链。

官方参考（2026-12-02）：
- https://vuejs.org/guide/typescript/overview
- https://v2.tauri.app/
- https://v2.tauri.app/start/prerequisites/
- https://uniapp.dcloud.net.cn/app/introduction.html
- https://uniapp.dcloud.net.cn/quickstart

逻辑架构：

    Web/PWA ───────┐
    Tauri 桌面 ────┤
    Tauri 移动 ────┼── HTTPS / 版本化 API ── Python 管理控制面
    小程序 ────────┘       (受限 API)          ├── Auth / RBAC / Audit
                                               ├── Accounts / Providers
                                               ├── Usage / Health / Jobs
                                               └── Media Adapter
    Hermes / CC Switch / Codex ── 既有协议 ── Go 模型网关（数据面）
                                               ├── 独立 WB2API
                                               └── SQLite / 私有文件 / 备份

控制面负责管理与诊断，数据面负责推理协议和调度；独立健康状态。桌面先作为本地或远程服务控制客户端，不将 Docker、账号池和网关强行打包到手机。桌面本地配置引导、托盘等能力后续按需实施。

建议目录（渐进迁移，不是立即搬家指令）：

    WorkbuddyCCswitch/
    ├── app/
    │   ├── core/                # config, errors, logging
    │   ├── services/            # gateway, accounts, media, usage, health
    │   ├── repositories/        # 存储适配
    │   ├── api/                 # 旧接口兼容及 /api/v1
    │   ├── security/            # 权限与审计
    │   └── static/              # 旧界面及新构建产物过渡
    ├── gateway-overlay/
    ├── wb2api-panel/
    ├── frontend/                # pnpm workspace，提交锁文件
    │   ├── apps/web/            # Vue SFC + TS + Vite
    │   │   └── src-tauri/        # 桌面及移动壳
    │   ├── apps/mini/           # 后期 uni-app
    │   └── packages/
    │       ├── contracts/       # API 类型、错误码及事件
    │       ├── api-client/      # browser/native/mini transport
    │       ├── domain/          # 纯 TS 业务规则和指标口径
    │       └── design-tokens/   # 色彩、间距、语义状态
    ├── scripts/
    ├── docs/adr/
    └── docker-compose.yml

旧接口先做行为测试再迁移；/api/v1 建立 OpenAPI 3.1 或经 PoC 验证的可生成类型的契约。服务端是授权、余额、任务、账本的事实来源，客户端仅缓存。

## 4. 终端功能及安全边界

| 功能 | Web/桌面 | Android/iOS | 微信/抖音小程序 |
| --- | --- | --- | --- |
| 状态、用量、故障摘要 | 完整 | 适配 | 授权脱敏摘要 |
| 账号、提供商、签到 | 按角色 | 默认只读，按需授权 | 不开放 |
| 密钥、二维码及凭据 | 可信管理环境独立权限 | 默认禁用 | 禁止 |
| 媒体任务 | 按权限 | 验证后开放 | 默认不开放 |
| 本地 Hermes 配置及系统操作 | 桌面可选受控操作 | 不开放 | 不开放 |
| 离线 | 非敏感缓存，注明时间 | 同左 | 最小缓存 |

Web 保留同源 Cookie、CSRF、RBAC；原生使用经安全审查的短期可撤销客户端授权及系统安全存储。Tauri capability 最小化、限制 IPC 和导航来源，禁止任意 shell。回环绑定默认，远端管理优先 VPN/SSH，明确批准的 API 经 HTTPS 暴露；CORS 精确白名单。小程序需独立最小权限 API、合法域名 HTTPS、隐私及主体资质审核；不转发私有管理界面或密钥，不承诺审核通过。

Windows/Linux/macOS 各自构建与安装验证；iOS 需 macOS/Xcode、签名和发布授权，Android 需 SDK/签名。缺环境标记 BLOCKED。自动更新验签、上一版本回退；先 Web，再桌面，再移动，最后小程序。

## 5. 分阶段任务及验收

| ID | 优先级 | 任务 |
| --- | --- | --- |
| S0-01 | P0 | 重新盘点 Git diff、真实部署目录、挂载、镜像和测试基线，保护已有改动 |
| S0-02 | P0 | 隔离安装锁定依赖，补跑权限、完整 Go 测试、支持时 race 检查及浏览器 E2E；记录结果和覆盖率 |
| S0-03 | P0 | 统一验证入口及 CI：Python/Go/TS、Compose、镜像构建、依赖和敏感信息扫描 |
| S1-01 | P0 | 主网关、Web、SQLite、媒体 config/auths/data 完整备份；私有加密、校验、保留策略、隔离恢复 |
| S1-02 | P0 | 随机初始密码、初始化门禁、会话过期、权限边界与审计；越权/无鉴权/跨站负向测试 |
| S1-03 | P1 | liveness/readiness/degraded 分层，区分进程、端口、API、上游、授权及推理可用性 |
| S1-04 | P1 | 统一 request_id/error_code/stage/retryable/耗时/全链路重试预算；保持 OpenAI 格式 |
| S1-05 | P1 | 媒体长任务隔离，验证 MCP 协议、流式转发、断开取消及并发限制，不靠延长超时修复 |
| S1-06 | P1 | 持续日志轮转、磁盘告警、修复通知 ResourceWarning、脱敏日志 |
| S2-01 | P1 | 以现有行为测试保护 Controller，逐项提取 gateway/accounts/media/usage 等服务 |
| S2-02 | P1 | /api/v1 契约、类型生成、SDK、错误模型；验证旧客户端继续运行 |
| S2-03 | P2 | 补丁清单：目的、依赖、测试、固定提交及构建 hash、上游替代与移除条件 |
| S3-01 | P1 | Vue Web PoC：登录、状态、用量，证明同源 CSRF/权限及离线构建 |
| S3-02 | P1 | 渐进迁移账号、提供商、签到、配置及媒体页面，旧入口保留至对照通过 |
| S3-03 | P2 | Tauri 桌面 PoC：连接、登录、状态、安全存储；Windows/Linux/macOS 分平台验证 |
| S3-04 | P2 | Android/iOS PoC：登录、用量、生命周期、网络恢复；关键插件不适配再评估 uni-app |
| S3-05 | P3 | 微信/抖音小程序只读 PoC：授权摘要、合规 HTTPS、真机验证及审核 |
| S4-01 | P1 | 指标字典、来源、时区、单位、缺失口径、人机流量分离；不以请求量猜价值 |
| S4-02 | P2 | 幂等账本、迁移、历史保护、故障注入；版本目录与原子指针等方式保障完整发布 |
| S4-03 | P2 | 经确认采集任务结果，分析成本、延迟、错误、返工和实际产出 |
| S5-01 | P2 | AI 运维诊断和预警；自动修复需独立授权；稳定后评估本地模型及独立提供商 |

S0 前置所有阶段；S1 核心风险和 S2 接口稳定后再迁移 UI。S3-01 可隔离验证；S4 口径分析可并行，真实数据迁移须通过门禁。S3-05 不阻挡主版本。

建议验收指标（先测基线再确认，不是实测值）：
- 回归：全部现有测试通过，新增正负用例，不删除失败测试。
- 稳定：模拟进程崩溃及依赖故障，按退避策略恢复，健康状态准确区分。
- 性能：隔离环境10并发状态查询 P95≤500ms（不含外部请求）；长媒体任务期间复测，记录环境、样本和错误率。
- 流式：首有效数据前有限重试；已有输出后中断标记不完整，避免重复输出；模拟401/403/429/502/EOF/SSE超时及取消。
- 数据：历史账本无非预期丢失，ETL 幂等，失败保留上一完整发布版本。
- 恢复：隔离恢复主栈和媒体栈，不并行使用生产账号；建议 RPO≤24h、RTO≤60min，实测后确认。
- 安全：未授权敏感 API 拒绝，越权、跨站、日志及客户端打包检查通过。
- 跨端：Web 360/768/1440px 响应式；桌面/手机逐平台构建、登录、退出、权限拒绝、断网与恢复测试；小程序逐端真机与合规验收。
- 发布：版本化产物、依赖锁定、构建证据、回滚演练、数据 schema 兼容。

## 6. Hermes 执行约束

1. 读本文件、README、Skill、已有数据分析提案及适用 AGENTS.md，重新确认基线。
2. 保护未提交改动；禁止 reset --hard、clean -fd、强推、批量覆盖和擅自删除。
3. 在隔离目录或工作树逐项实施；未提交改动不自动进入新工作树，先明确依赖及基线。
4. 每项任务先定义范围、验收与回滚，最小变更。注释仅解释非显然约束；技术取舍记 ADR。
5. 真实推理、扫码、扣费、上游账号操作、生产配置、重启、数据迁移和对外发布须单独授权；默认使用模拟数据。
6. 凭据、密钥、二维码不得进入 Git、日志、截图、文档及 Agent 上下文。
7. 失败保留复现证据，修复根因；禁止跳过测试、虚构结果或盲目增加重试。
8. 每任务记录 ID、依赖、状态、变更、验证命令/结果、风险、回滚、更新时间；状态 TODO/IN_PROGRESS/DONE/BLOCKED/DEFERRED。
9. 每阶段报告 DONE/PARTIAL/BLOCKED；未验证平台明确标记，依赖验收后继续。遇授权门禁暂停危险操作，继续独立安全任务。
10. 维护 docs/重构实施记录.md、docs/adr/；不反复改写原始审查结论。

## 7. Hermes 第一轮指令

    /goal 阅读 docs/CCswitchWB-2.0-工程治理与跨平台重构规划.md。
    按阶段完成 CCswitchWB 2.0 工程治理及跨平台建设。
    第一轮执行 S0-01 至 S0-03：基线盘点、隔离验证、持续集成。
    保护未提交改动和运行服务，不覆盖、不重启、不变更生产数据。
    维护任务记录、验证证据、风险与回滚方案。
    跨平台采用 Vue 3 + TypeScript + Vite，先 Web 再 Tauri 桌面，
    Android/iOS 根据 PoC 推进，微信/抖音用 uni-app 独立受限 UI。
    共享 API 契约和业务规则，不强行共享全部 UI。
    先治理再扩展，逐项验收，不以代码行数及平台数量作为成功标准。
    缺少工具链或授权标记 BLOCKED，继续不依赖该门禁的安全事项。

## 8. 完成定义

2.0 必需：稳定 Web、旧接口兼容、安全及恢复机制、API 契约、可重复构建和观测能力。桌面独立里程碑，移动与小程序按真实需求逐步实施。任何平台未实测不得宣称支持。以降低故障和维护成本、数据可追溯及可恢复为成功标准。
