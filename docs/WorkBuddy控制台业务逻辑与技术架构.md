# WorkBuddy 控制台业务逻辑与技术架构（本地核验版）

**核验日期：** 2026-12-03
**源码基线：** `main@04cf5f60462e45a93fdbe1d1aab70e4edc925c67`
**适用范围：** 本仓库中的控制台源码与 Compose 配置；不声称核验 NAS 或任何生产部署。

外部说明已原文保存为 [外部参考](WorkBuddy控制台业务逻辑与技术架构说明-外部参考.md)。本文件仅记录本地源码能够支持的结论，并标出该版本与本仓库的差异。核验过程未读取生产凭据或账号数据，未调用认证、签到或模型接口，也未修改运行服务。

## 1. 系统职责与边界

本项目不是官方 WorkBuddy 客户端，而是由 Python 管理控制面和 Go 模型网关组成的自建控制台。管理面与模型调用入口分离：浏览器不直接读取账号凭据，Hermes 等客户端调用 Go 网关提供的模型协议接口。

| 层级 | 本地实现 | 主要职责 |
|---|---|---|
| Web 界面 | `app/static/index.html` | 账号、额度、用量、签到及登录会话展示，提交管理操作 |
| 管理与鉴权 | `app/controller.py`、`app/console_routes.py`、`app/permissions.py` | 汇总状态、校验输入、账号及提供商管理、登录会话、角色权限和 CSRF |
| 模型网关 | 固定上游提交加 `gateway-overlay/` | 协议处理、账号调度、额度、签到及状态持久化 |
| 部署 | `docker-compose.yml` | 主控制台、Go 网关及独立 WB2API 服务的容器化运行 |
| 私有存储 | `data/gateway/`、`data/web/` | 凭据、网关状态、签到状态、账号设置及管理数据库 |

以下边界应持续保持：账号配置不等于授权有效；授权有效不等于额度已实时确认；额度可用不等于签到成功；前端操作完成不等于官方服务已确认。

## 2. 查询与鉴权链路

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant F as Flask 管理入口
    participant C as Python 控制器
    participant S as 网关状态快照
    B->>F: GET /api/summary
    F->>F: 登录、角色权限检查
    F->>C: status()
    C->>S: 读取 workbuddy-status.json
    C->>C: 合并本地账号设置及会话信息
    C-->>F: 汇总结果
    F->>F: 补充 capabilities，按权限删减敏感字段
    F-->>B: JSON
```

- `GET /api/summary` 是页面主要状态来源，返回账号、网关存活、快照更新时间、签到设置、登录会话、用量入口等。
- 管理 API 要求有效登录与角色权限；POST 还受 CSRF 和同源检查约束。
- 不具备 `accounts` 权限的会话不返回登录会话信息；不具备 `keys` 权限时不返回 Hermes 密钥展示信息。
- 状态读取失败返回空账号和零时间戳，不能把这种降级响应当作账号已被删除或官方授权已失效。
- 快照的新鲜度判断为 `-5 <= time.time() - updatedAt <= 35` 秒，签到显示还受当天记录和网关状态影响。

源码依据：`app/controller.py:384`、`app/checkin.py:58`、`app/permissions.py:345`、`app/static/index.html:604`。

## 3. 账号与扫码登录

### 3.1 账号数据

凭据采用 `workbuddyN.json` 命名。控制台单独保存备注、用途、置顶、排序和保留额度，不应将这些管理操作与官方授权失效混为一谈。

| 文件或路径 | 本地语义 |
|---|---|
| `data/gateway/workbuddyN.json` | 私有账号凭据；禁止将内容写入文档或日志 |
| `data/gateway/.disabled/` | 用户从控制台移除账号后，原凭据的移动目标 |
| `workbuddyN.json.checkin-only` | 仅签到账号标记，不参与常规模型账号池 |
| `workbuddyN.json.auto-checkin` | 账号级自动签到覆盖设置 |
| `data/gateway/reserve.json` | 账号保留额度；默认值为 100，属于本地调度策略 |
| `data/gateway/pins.json` | 置顶账号及其优先级 |
| `data/gateway/order.json` | 手动排序，供置顶组内及同到期等场景使用 |
| `data/web/labels.json` | 账号备注映射 |
| `data/gateway/workbuddy-status.json` | Go 网关生成的状态快照 |
| `data/web/.preserve-checkin-once` | 启动时保留签到调度状态的一次性标记 |

签到调度状态由 Go 网关维护。本仓库测试可见 `checkin-state.json`，但具体生产路径应以构建后的上游源码及部署配置为准，不通过删除记录修复签到异常。

### 3.2 当前登录流程

```mermaid
flowchart TD
    A[打开扫码窗口] --> B[查询现有等待会话]
    B -->|已有| C[恢复原会话展示]
    B -->|没有| D[POST /api/accounts]
    D --> E[分配新文件名并启动登录子进程]
    E --> F[轮询 GET /api/session]
    F --> G{会话结束}
    G -->|生成凭据| H[提示登录完成并刷新]
    G -->|未生成凭据| I[提示取消、超时或失败]
```

- `add_account()` 使用登录锁与会话锁，并启动 `workbuddy-gateway login -auth <filename>`。
- 二维码和短期登录输出保存在会话内存中；取消只终止对应登录子进程，不停止网关。
- 前端取消按钮调用 `POST /api/session/cancel`；默认 `LOGIN_TIMEOUT` 为 300 秒，Compose 当前也显式配置为 300。
- 超时由读取会话视图时检查并触发停止；后台 `_pump()` 在进程结束后负责等待、必要时终止及升级强制结束。

**尚未合入外部版本的关闭窗口修复：** 当前关闭按钮、遮罩及 Escape 只隐藏窗口并停止轮询，不调用取消接口。重新打开时会恢复原会话，但原文所述 `closeLoginModal()` 统一取消行为在当前源码中不存在。

**尚未合入原账号重新认证：** 当前 `/api/accounts` 仅接收 `checkinOnly` 并新建账号，没有 `reauthFile`、`_finish_reauth` 或 `_disabled_reauth_identity`。新文件编号保留 `.disabled/` 中已占用的名称，但没有证据表明会识别外部版本所述的 `.json.disabled` 官方失效标记。

源码依据：`app/controller.py:663`、`app/controller.py:678`、`app/controller.py:703`、`app/console_routes.py:30`、`app/static/index.html:1230`、`app/static/index.html:1308`。

## 4. 额度、签到与模型调用

### 4.1 当前额度口径

- Python 汇总 Go 快照中的 `quotaKnown`、剩余额度、已用额度及到期时间。
- `reserve.json` 只影响本地选号：剩余额度低于保留值时跳过该账号；它不是官方新增额度。
- 到期提醒按当前剩余额度与额度周期结束时间汇总，未知或已过期窗口不计入可用额度。
- 当前前端按 `quota.known` 汇总剩余额度；不能仅凭该布尔值认定它是刚刚完成的实时查询。

**外部版本的独立实时/缓存额度口径未进入本仓库：** 本地源码未使用 `QuotaObservedAt`、`QuotaQueryStatus`，也未实现 `auth_rejected`、`query_failed` 这组查询状态或 360 秒额度观测窗口。后续应将它作为独立兼容变更评估，而不是在文档中提前宣称已修复。

### 4.2 当前签到链路

```mermaid
flowchart TD
    A[前端手动签到] --> B{summary 中 manualEligible}
    B -->|否| C[按钮禁用]
    B -->|是| D[POST /api/checkin/manual]
    D --> E[Python 校验文件名、用途及私有锁]
    E --> F[私有 Unix Socket /checkin]
    F --> G[Go claimManualCheckin]
    G --> H[与自动签到共用状态、锁和尝试记录]
    H --> I[官方请求及结果持久化]
    I --> J[前端刷新快照]
```

- 页面资格由快照新鲜度、网关存活、私有 Socket、当天记录及 `manualReady` 共同决定。
- Go 端允许在有效时间窗口内对失败记录显式重试；对 `pending` 或 `missed` 且尚无尝试的记录允许一次手动操作。自动重试限制不因手动入口而取消。
- 本地领取任务时先将状态改为 `running` 并持久化，因此“本地尝试”与“官方已收到请求”必须区分。
- Python 对网络异常等不确定结果返回“尚未确认，请稍后刷新状态”，不直接记为成功。
- 签到日期按 UTC+8 计算；具体自动调度窗口与官方限制仍以构建后的 Go 源码及官方响应为准。

**外部版本的认证恢复机制未进入本仓库：** 本地没有 `auth_health.go`、`reauth_continuity.go` 或对应补丁链，也没有 `reauth-ready`、`authRecoveryReady` 的使用记录。不能声称当前版本已具备签到前授权健康检查、Token 续期后的认证证明连续性或失效账号受控恢复。

源码依据：`app/checkin.py:22`、`app/checkin.py:58`、`app/controller.py:832`、`app/manual_checkin.py:20`、`gateway-overlay/manual_checkin.go:42`、`gateway-overlay/manual_checkin.go:61`。

### 4.3 模型网关构建边界

`scripts/build_gateway.py` 固定上游 `CangShui/workbuddy-gateway` v1.14.47，提交为 `e142dd7640fc5e87541a3e5a51d3ae2e52c4317e`，构建前验证提交、按顺序应用补丁、复制 Go overlay 并运行测试。外部参考中的上游版本与本仓库一致，但其授权健康及认证恢复补丁不在当前补丁清单中。

本次只核对构建入口与 overlay，没有重新审计上游完整的模型路由、重试、Token 续期或授权停用实现，因此不对这些内部细节作当前版本结论。模型请求失败不能默认无条件重试或切换账号，应以构建后的源码和测试为准。

## 5. 当前管理 API

所有下列接口都经过 `app/permissions.py` 的登录及权限校验；完整权限映射以该文件为准。

| 方法与路径 | 当前功能 |
|---|---|
| `GET /api/summary` | 控制台状态与角色能力汇总 |
| `GET /api/session?id=...` | 查询指定登录会话 |
| `POST /api/accounts` | 新建账号登录会话，支持 `checkinOnly` |
| `POST /api/session/cancel` | 取消指定登录会话 |
| `POST /api/accounts/move`、`/api/accounts/promote` | 修改账号用途 |
| `POST /api/accounts/remove` | 将凭据移入 `.disabled/` |
| `POST /api/labels` | 更新备注 |
| `POST /api/reserve` | 更新保留额度 |
| `POST /api/pins`、`/api/order` | 更新置顶和手动排序 |
| `POST /api/checkin/manual`、`/api/checkin/all`、`/api/checkin` | 手动或批量签到 |
| `POST /api/checkin/settings` | 全局或账号级自动签到设置 |
| `GET /api/usage`、`POST /api/usage/refresh` | 读取或刷新用量快照 |
| `GET /api/providers`、`POST /api/providers/add`、`edit`、`remove` | 提供商管理 |
| `GET /api/hermes/key` | 按权限获取 Hermes 接入密钥 |
| `GET /api/media/status` | 查询独立媒体服务状态 |

`POST /api/accounts` 的 `reauthFile` 不属于当前接口；外部文档中的接口表是历史版本清单，不是本仓库的完整 API 契约。

## 6. Compose 默认拓扑

| 项目 | 当前配置 |
|---|---|
| Compose 服务及默认容器名 | `workbuddy-hermes` |
| 默认镜像标签 | `workbuddy-hermes-stack:local` |
| 默认绑定地址 | `127.0.0.1`，仅允许回环或私有 IPv4 |
| 控制台端口 | 默认 `8080:8080` |
| 模型网关端口 | 默认 `8317:8317` |
| 本地桥接端口 | 默认 `8318:8318` |
| 私有挂载 | `./data/gateway:/data/gateway`、`./data/web:/data/web` |
| 容器内网关 | `/app/bin/workbuddy-gateway` |
| 独立媒体服务 | `wb2api-panel`，默认仅映射回环端口 `7863` |

这些是仓库默认配置，不是 NAS 实测结果。实际端口可被环境变量覆盖；外部文档中的 18080 等历史端口不能替代现网核验。管理和模型入口默认不直接暴露公网，远程管理应使用受控内网或 VPN。

## 7. 外部优化版本的引入清单

以下项目目前只有外部文档证据，没有对应源码，因此状态均为**待取得源码后评审**，不是已完成功能，也不据此宣称本地存在同样故障。

| 外部版本事项 | 本地核对结果 | 后续验收要点 |
|---|---|---|
| 原账号重新认证及缺失凭据恢复 | 未实现 | 新旧 UID/组织身份一致、临时目录隔离、失败不覆盖旧凭据、热加载及角色权限 |
| 关闭窗口统一取消登录 | 未实现；当前仅隐藏窗口 | 关闭/取消/遮罩/Escape 行为一致，处理尚未返回会话 ID 的竞态，进程清理后才结束会话 |
| `.json.disabled` 失效身份标记与编号保护 | 当前 Python 控制器未使用 | 与 `.disabled/` 目录明确区分，防止文件名复用和跨账号覆盖 |
| 授权健康检查与认证恢复 | overlay 及补丁清单中不存在 | 区分本地尝试和官方请求，超时/失败不盲重试，不突破官方限制 |
| Token 续期后的认证证明连续性 | 未找到对应实现 | 正常续期保持身份及证明一致，禁止伪造认证或重置签到记录 |
| 实时与缓存额度分离 | 未找到独立观测时间和查询状态 | 分别汇总实时与缓存额度，展示观测时间，授权失效不沿用为实时可用额度 |
| 官方失效后的重新认证与补签 | 当前无完整链路 | 使用合成凭据及隔离上游测试，再由用户单独完成真实官方认证验收 |

取得优化版本源码时，应保留其许可证、作者与来源信息，先进行只读差异审查，再拆成小变更合入；不能用说明文档替代实现、测试或生产验证。

## 8. 本次文档补充的验证与边界

- 用户附件 SHA-256 为 `0bab892e327b39a097ecdbbd0fa4d6032b8ed8c93b83457bbfccf615c65f3c42`；首次逐字节核对后，仅为通过 `git diff --check` 去掉了三个 Markdown 行尾空格，正文未改。项目副本 SHA-256 为 `e7b15ddfcd19a818a8074868955a2d63f5f86ca888c7bf225323bc3a5dfdd354`。
- 本地核对覆盖上述引用的 Python、HTML、Go overlay 与 Compose 文件；没有扫描或输出任何账号凭据。
- 本次只新增和链接文档，不修改控制台行为，因此未把此文档工作宣称为功能测试或生产验收。
- 回滚只需移除本次新增文档及 README/实施记录中的对应链接，不涉及数据、镜像、服务或回滚数据库。
