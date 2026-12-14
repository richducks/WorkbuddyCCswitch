# CCswitchWB / WorkbuddyCCswitch 协作规则（token 节流）

本仓库历史上是本地 token 消耗最高的项目族（Hermes 全 profile 约 10.89 亿 + WorkBuddy/Codex 账本约 2.13 亿）。以下约束适用于所有 AI 编码会话（Hermes / Codex / WorkBuddy），不改动任何生产功能，目的是压低后续 token 消耗。

1. **会话分治**：一个会话只做一件事，换阶段即开新会话；单会话 gross token 达 2000 万或对话达 50 轮就把结论写入仓库文档并重开；严禁在超 3 亿 token 的旧会话继续工作。跨会话交接靠仓库内文档/diff，不靠会话历史。
2. **禁止多 worktree 泛化**：同一变更只在一个 worktree/分支实现；方案对比用 diff/patch，不重复全量实现；合并后立即提交或清理。（main 上 12-07 至今积压的未提交改动即为反例。）
3. **验收分层**：保留 Brooks 工程 + Jobs 产品两轮验收，但只审本次变更集 + checklist，把 diff 交给验收会话，禁止为验收重读全项目。
4. **元工作限额**：用量分析/图表/对比等自我复盘单列预算 ≤500 万 token/周（目标占比 <5%）；统计用只读 DB 查询 + 脚本聚合，不让模型逐条读日志/记录。
5. **模型选择（仅建议，切换由用户手动执行）**：日常 UI/配置/报表用轻量模型，gpt-6.2-sol 只用于架构与疑难；reasoning_effort 默认 medium，普通任务不开 ultra/max；agent 不得自行改模型配置。

**边界**：不碰模型配置、不删数据/目录、不改生产逻辑，除非用户明确授权。所有数据库查询用只读 URI（mode=ro）。
