# 媒体管理重构验收版

2026-12-11 起：**本页已提升为生产基线**。唯一源文件是 `app/static/index.html`，本目录的 `index.html` 是指向它的符号链接（内容一致，勿再单独改）；18080 容器直接服务该文件，镜像 `workbuddy-hermes-stack:local`。此前 R3/R4/R5 候选页与 s1 预览容器已停用，不再并行维护。

2026-12-07 建版时仅供本机验收，不切换生产（历史说明，已被上一条取代）。

- 入口 http://127.0.0.1:18082/#mediaCard；生产 http://127.0.0.1:18080/ 不变。
- 验收账号 admin，临时密码在 /tmp/wbcc-media-preview-20261207/password，权限 0600。
- index.html 为候选页面；serve.py 复用原登录、RBAC、CSRF、媒体代理并以隔离夹具提供文本数据；test.mjs 为浏览器验证。
- wbcc-media-preview-panel 使用实际媒体程序、独立空账号池及随机密钥，位于禁止外网访问的内部 Docker 网络；web 容器仅向宿主机环回发布 18082。
- 六个一级菜单、媒体五个业务分组和十二个原有子页已映射；保留导航宽度和折叠；增加业务面包屑、顶栏标签、原生总览、主题切换与媒体子路由刷新恢复。
- 媒体总览仅显示实际健康接口提供的状态与账号数；积分、任务统计、排名等待核实接口。媒体细节仍使用原面板 iframe；表格密度、列宽、详情抽屉、任务分类、全局日志和 iframe 原生化未完成，禁止视为最终版本。
- 首次测试发现媒体总览刷新后因 Vue 权限渲染时序回退到工作台；改为 nextTick 后桌面及 390px 回归通过。尚未验证所有子页的真实账号写操作和完整生产数据。
- 生产切换须另经用户确认，并完成全量回归、镜像构建、备份和回滚演练。此候选未改动正式入口文件。
- 账号池三条细化（仅候选 index.html）：①「来源 / 状态」拆为「来源」「状态」两列，状态显示文字+圆点，账号池工具栏新增状态筛选（全部/在线/离线/未知，客户端筛选不发请求），状态列可排序；②「额度（积分）」改为「剩余积分」，只显示剩余值，批次明细仍可在展开项核对；③「保留积分」改为分栏结构，最低保留值在左、触发消耗值在右，批量栏同序，读写仍按 data-kind 不受顺序影响。筛选无结果时提示「没有符合当前状态筛选的账号」。代签到表保持原合并列，控制改动范围。
- 验证 2026-12-07：脚本块语法检查通过；账号池表头 10 列与 tbody colspan=10 一致；Playwright 实测（1440px + 390px）表头/每行 10 格/状态文字与圆点/剩余积分无「剩余 / 总额」/保留输入顺序与 flex row/状态筛选分区（注入离线+未知混合状态后 1/1/0）/状态列排序/无横向溢出/无页面异常；既有 test.mjs 桌面与 390px 回归通过。注意：文件级 bind mount 在覆盖 index.html 后需 `docker restart wbcc-media-preview-web` 才能被容器内进程看到新版本。

- 评论1（2026-12-08，媒体账号管理「系统套系统」）：`#mediaPanelPage` 的 `accounts` 视图不再用 iframe 套整个面板，改为本页原生账号池（KPI + 账号/站点/剩余积分/总额度/状态/最近到期/最近成功 7 列），数据走同源 `/panel/api/overview` 代理（密钥仅服务端）；新增「添加账号 / 刷新 / 在面板中完整管理」，其它 11 个面板子页仍用 iframe。仅改候选 index.html 与线上 18080 容器 `/app/app/static/index.html`（md5 fe0cf4eb4a96caae7feea3f012248388 双向一致），未动工作区其它未提交改动。验证：内联脚本 `node --check` 通过；本地 mock（真实 overview 数据 + Vue + `/api/summary`）headless Chrome `--dump-dom #media/accounts` 实测原生容器可见、iframe hidden、2 行账号（王英东/欢乐多）、KPI 与状态渲染、无 JS 异常；`#media/proxies|models|taskscenter` 仍走 iframe（native hidden）。桌面预览桥不可用，未做登录态实机点击，属剩余风险。
- 停用验收环境：docker stop wbcc-media-preview-web wbcc-media-preview-panel（仅停止验收容器）。
