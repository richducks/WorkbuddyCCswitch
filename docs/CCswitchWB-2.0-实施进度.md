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
- 验证：`python3 -B scripts/test_workbuddy.py`（S0-03 才创建统一入口，基线 60 项）；
  在此之前逐项跑：`python3 -B scripts/selftest.py`、`python3 -B scripts/test_console.py`、
  `python3 -B scripts/test_permissions.py`（需 flask：用 $TMPDIR 下临时 venv
  安装 flask/flask-appbuilder/flask-wtf/flask-login/sqlalchemy 后运行，勿装进系统）。
- 网关：容器 `workbuddy-hermes`，console 127.0.0.1:18080（额度看板），
  gw 8317，bridge 8318。调度策略 `WB_SCHEDULING_STRATEGY=expireFirst`。
- 额度口径：`/api/summary` 中 loaded + schedulingEnabled + 非 checkinOnly +
  quota.known 且 remaining ≥ reserve 的账号余额之和。**`eligible` 字段不可用**
  （含签到缓存，恒 False）。

## 任务状态

| ID | 优先级 | 状态 | 备注 |
| --- | --- | --- | --- |
| S0-01 | P0 | 完成 | 23 modified + 6 untracked 全量盘点，分组为 5 组提交（a125e32…343c13e）；验证全绿 |
| S0-02 | P0 | **← 当前任务** | 锁定依赖 + 权限/Go 全测/race/E2E，记录结果与覆盖率 |
| S0-03 | P0 | 待办 | 统一验证入口与 CI（Python/Go/TS/Compose/镜像/依赖/敏感信息扫描） |
| S1-01 | P0 | 待办 | 全量备份：主网关/Web/SQLite/媒体 config auths data；加密+校验+保留+恢复 |
| S1-02 | P0 | 待办 | 鉴权加固：随机初始密码、初始化门禁、会话过期、权限边界、审计、负向测试 |
| S1-03 | P1 | 待办 | 分层健康检查 liveness/readiness/degraded |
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

## 终止说明

（额度耗尽时在此追加收尾记录：最后一轮任务、未完成事项、恢复后的接续点。）
