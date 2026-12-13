# Vue 量化工作台

生产源码只在此目录维护。先在这里执行 `npm ci`、`npm test`、`npm run build`。打包直接写入项目 `web/v2/` 的固定文件，沿用服务端登录和同源接口。开发环境需要 Node 20.19+ 或 22.12+；部署不需要 Node、独立样例服务或 MySQL 样例库。

- 普通入口 /、/#cockpit、/#desk 转向 Vue；按账户切换时销毁旧组件、取消未完成的读取。直接访问 /v2/#paper/home 或 /v2/#live/home。实盘确认仍在单独的人工操作页面。
- /api/overview、/api/status、/api/autopilot 的首页快照在页面可见时每 30 秒读取；独立曲线通过 /api/equity 读取，按 7/30/60 个自然日切换，5 分钟刷新。横轴按快照顺序，不插补。区间收益＝末值/首值−1，回撤＝当前值/此前含当前最高值−1；不是排除出入金的策略收益。缺记录或快照无效不计零。
- 模拟盘首页“决策速览”复用 /api/autopilot 的 paper_brief，不额外请求。近 30 条决策内最多显示 3 条回执，成交需匹配模拟账本。上次自动成交单独读取，可来自更早的决策、持仓计划或规则。模型调用按全系统近 7 天、账本最后 384 KiB 展示，巡检与委员会分别统计；后续成功仅表示模型接口有返回，不保证充值、整场审核或成交成功。只有当日有效且监控运行的收盘恢复计划才显示复查时间。
- 投研委员会顶部的“批准后复盘”单独读取 /api/committee/outcomes?account=paper 或 live。只读本地账本，查询异常不会遮住原审核列表；时间覆盖按周一到周五估算，不作为交易许可。
- 模拟盘持仓成交页可见且读取正常时，每 30 秒更新账户快照和最近 200 条成交。按 trades.source、side 和 decision_id 区分 AI 买卖、持仓计划、规则和手工记录；不按备注推断，缺少 AI 决策号的记录标为待核实。已实现盈亏来自卖出记录 pnl，不再重复扣费。筛选和展开说明均在本地完成，不触发交易。
- 今日选股、委员会、持仓和模型用量沿用各自接口。打开首页不下单、不启动监控、不调用模型。模拟盘失败会议的手动重试仍需确认费用。
- 行情页 /v2/#paper/market 或 /v2/#paper/market/sh600694 使用共享自选快照，行情从同源 /api/stock 读取。切股、切周期、手动刷新才读取个股；切换技术指标在本地完成。复用 /echarts.min.js，不走第三方 CDN。管理自选仍使用原版工具。
- 工具菜单使用 /?tools=paper#watch 等显式账户链接。历史工具入口及应急首页 /?tools=paper#cockpit 由 web/index.html 提供。订单确认走 /?tools=live#orders。不要在登录链接或打包文件中写凭据。

验收：根目录运行 `python3 -m unittest discover tests`，此目录运行 `node tests/browser-smoke.mjs` 和 `node tests/cockpit-visual.mjs`（Chrome，隔离样例）。发布前确认服务器已支持 /v2/ 和相应 Python 接口；同时备份 web/index.html 与 web/v2/，先发布 v2 再切换入口。回退需一起还原。不得用本地数据库或配置覆盖服务器。
