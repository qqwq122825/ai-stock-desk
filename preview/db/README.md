# 预览数据库：一个新 MySQL，不是现网库的备份

需要普通用户权限、Python 3.9+ 以及 PATH 中的 Oracle MySQL 8.x/9.x 服务端和客户端（mysqld、mysql）。此脚本面向 macOS/Linux 的本地沙箱；不是生产安装器。在仓库根目录运行：

```sh
DB_DIR="$(python3 preview/db/sandbox.py start)" || exit 1
. "$DB_DIR/runtime.env"   # 私密；仅用于启动本地预览 API，不要写入 Git 或发送给别人
python3 preview/db/sandbox.py check "$DB_DIR"
# 完成浏览体验并先停 API 后：
python3 preview/db/sandbox.py stop "$DB_DIR"
```

每次 start 都创建新的、仅当前系统用户可访问的临时目录和样本库，不读取已有 MySQL 配置或项目 data/，不占用 3306。MySQL 经典协议只监听私有 Unix socket，X Protocol 关闭；新实例初始化完立即给本地管理员和三个表的 SELECT 用户设置不同随机密码。运行时的 API 只需 runtime.env 中的读权限，不需要 admin.cnf。stop 会校验服务器的数据目录、socket 和禁用 TCP 的状态后正常关停，保留专用目录，不清除用户数据；再次 start 会得到一套**新**的样本。

- **schema.sql**：仅建 screens、candidates、committee_runs 的页面所需列、外键和查询索引。不是完整的旧库 schema；不能在本库运行旧监控/交易进程。
- **fixtures.sql**：5 个纯演示候选、一批旧样本及故意设置的跨账户数据，便于验证“最新模拟盘”及不同审核状态；不包含真实行情和凭据。
- **grants.sql**：只给 stock_preview_ro@localhost 对三张预览表的 SELECT，不授予写/建表/管理权限；预览 API 另外过滤 paper 账户。此为**测试库**，表中的 live 仅为假数据隔离样例，不能把真实数据导入后当作生产账户权限系统。
- **sandbox.py check**：确认目标实例、模拟候选数，并真实尝试一个不可能更新任何行的 UPDATE，要求数据库返回 MySQL 1142（拒绝 UPDATE 权限）。
- **无自动迁移/复制**：脚本不会接入现有 MySQL、SQLite、服务器或模型。需要持久化迁移，应单独设计完整的结构/回填/校验流程。

MySQL 官方依据：[本地初始化](https://dev.mysql.com/doc/refman/8.4/en/data-directory-initialization.html)、[skip_networking 仅开放本地连接](https://dev.mysql.com/doc/refman/8.4/en/server-system-variables.html#sysvar_skip_networking)。
