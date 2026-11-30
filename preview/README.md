# Vue 3 + MySQL 模拟盘预览
**这是并行开发版，不是生产升级脚本。** 界面只看模拟盘候选和审核详情；五个虚构样本用于观察不同状态，不会创建会议、调用模型、发微信或下单。旧驾驶舱仍从原项目启动。

### 本机启动
1. 在普通用户账户准备 Python 3（推荐 3.11+）、Node.js（推荐本机已验证的 24.x）/npm、Oracle MySQL 8.x 或 9.x 的 `mysql` 和 `mysqld`。无需启动系统 MySQL 服务，不支持把现有库地址填入脚本。
2. macOS 双击本目录的 **start.command**，或在仓库根目录执行：
   ```sh
   ./preview/start.command
   ```
3. 访问 [http://127.0.0.1:18768/](http://127.0.0.1:18768/)。点击有会议记录的候选查看详情，列表和滚动位置保留；刷新只读数据。退出在启动窗口按 Ctrl-C。端口冲突时可指定 `PREVIEW_HTTP_PORT=18769 ./preview/start.command`。

脚本安装预览专用虚拟环境和锁定的前端依赖、编译静态资源、初始化**独立临时 MySQL**，再启动提供 API 和静态页面的单一 Python 进程；安装步骤需要能访问相应包仓库。旧服务无需停止或重启。每次启动都会创建新样例，不会从旧库导入。停止后临时目录保留，方便复核；多次启动会占用磁盘。不要复制、上传或提交该目录（含本次私有凭据）。

### 可验证的三项隔离
- 数据库仅通过新建的 Unix 套接字连接；Python 只使用预览库与专用只读账户，网页同源读取 `/api/v1/`，没有模型密钥或数据库口令。
- 候选只来自最新 paper 筛选批次；同一股票只取最新 paper 会议，不让隔离样本中的 live 审核覆盖。真实线上数据、配置和交易库不在本分支。
- 本版只监听环回地址，仅供本机使用，**请勿经公网、隧道或宝塔反代公开**。正式鉴权、生产数据结构核对、写入幂等与账务对账是后续工作，而非本次已完成的功能。

### 自检
```sh
# 原系统的回归（使用隔离环境运行，不连接线上）
python3 -m unittest discover tests
# 预览查询/路由的离线单测
python3 -m unittest discover -s preview/api -p 'test*.py'
# 前端
(cd preview/frontend && npm ci && npm test && npm run build)
# 已启动预览后，直接核对真实 HTTP 返回（仅用演示实例）
python3 preview/smoke_http.py --port 18768
```
如需单独运行数据库，在仓库根目录执行 `DB_DIR=$(python3 preview/db/sandbox.py start)`，再执行 `python3 preview/db/sandbox.py check "$DB_DIR"`；停止用 `python3 preview/db/sandbox.py stop "$DB_DIR"`。它只操作本次创建的私有实例，不操作系统数据库。不需要查看或发送 runtime.env 的内容。

[架构解析与迁移顺序](ARCHITECTURE.md)
