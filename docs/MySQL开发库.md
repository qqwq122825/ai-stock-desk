# 共享 MySQL 开发库

Mac、云端和服务器的开发进程使用同一个 MySQL 库，提交后的业务数据可被其他端重新查询。每个开发端通过自己的 `AI_STOCK_DATA_DIR` 保存登录配置、日志和文件资料，通过 Git 同步代码。

当前适配面向 MySQL 5.7 及以上版本。服务器已有宝塔 MySQL 5.7.44，可为本项目添加专用开发库和账号。数据库使用 InnoDB、utf8mb4 和区分大小写的字符串键。依赖由 Python 虚拟环境直接安装。

## 安装和连接

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

在宝塔「数据库 → 添加数据库」创建 `ai_stock_desk_dev` 和专用账号 `stock_dev`，账号权限限于该库。将连接配置和新密码分别保存在站点目录之外的私有文件中。示例结构见 [mysql.example.json](mysql.example.json)。密码文件内容为密码本身，文件和连接配置权限均设为 `600`，所属用户与应用启动用户一致。

Web 和 CLI 使用相同的两个环境变量选择 MySQL。

```sh
export AI_STOCK_DB_BACKEND=mysql
export AI_STOCK_DB_CONFIG=/www/ai-stock-desk-dev-data/mysql.json
.venv/bin/python agent_cli.py database status
```

`database status` 只检查连接，显示版本、地址、库名和用户。配置错误或连接失败会退出并报错。连接配置文件位于 Git 仓库之外。

本机开发可通过已有 SSH 连接把本机 `13307` 转发到服务器 `127.0.0.1:3306`，本机连接文件使用 `host=127.0.0.1`、`port=13307` 和同一库名。SSH 用户、端口和认证方式使用已核实的服务器连接信息。直接跨网络连接 MySQL 时应配置并验证服务端 TLS 证书。

示例中的 `ssl_ca` 和 `ssl_server_name` 是可选 TLS 字段：`ssl_ca` 指向从服务器可信取得的公开 CA 证书；`ssl_server_name` 指定证书上的预期名称，必须搭配 `ssl_ca`。例如通过 IP 或 SSH 回环转发连接时，`host` 仍填写实际连接地址，`ssl_server_name` 可填写经核实的 MySQL 证书 CN。证书名称随实例而异，需核对后替换。客户端只需公开 CA 证书，不复制服务器私钥。

设置这两项后，客户端强制 TLS，验证证书链和名称，不改变系统 DNS，也不接受名称不匹配的证书。PyMySQL 1.2.4 的公开 socket 入口负责连接地址与证书名称的分离。未配置 TLS 时可同时省略示例的这两项；直接公网连接应保留证书验证。无 SAN 的旧证书是否可用还受客户端 Python/OpenSSL 的证书规则影响，必须在实际客户端验证。

## 导入服务器已有业务数据

首次导入前选择一个空的专用开发库。显式指定 SQLite 源文件，程序以只读方式取得一致性快照，然后在 MySQL 事务中导入业务表和原始主键。目标已有业务记录时导入会拒绝执行。

```sh
.venv/bin/python agent_cli.py database import-sqlite \
  --source /www/ai-stock-desk-data/stock.db
```

导入只处理数据库。开发端另行准备自己的登录配置、凭据和所需文件资料。需要空白开发库时，使用 `database init` 创建表和默认业务数据。

## 宝塔添加开发 Web

在「网站 → Python项目」为开发代码目录添加一个独立项目，启动用户选择 `www`，启动命令使用该项目虚拟环境中的解释器。

```sh
/www/wwwroot/ai-stock-desk-dev/.venv/bin/python \
  /www/wwwroot/ai-stock-desk-dev/app.py \
  --host 127.0.0.1 --port 18080 --no-monitor
```

项目环境变量设置如下，路径应替换为实际部署位置。

```text
AI_STOCK_DATA_DIR=/www/ai-stock-desk-dev-data
AI_STOCK_DB_BACKEND=mysql
AI_STOCK_DB_CONFIG=/www/ai-stock-desk-dev-data/mysql.json
```

开发登录密码通过私有配置或 `AI_STOCK_PASSWORD` 单独设置。开发验收使用 fixture 行情和临时数据。当前正式项目的 `8686` 服务由 systemd 管理，开发项目使用独立端口。

## 备份与恢复

MySQL 备份使用一致性事务，按批次写出带表结构描述、列信息和自增高水位的私有压缩备份。

```sh
.venv/bin/python agent_cli.py database backup \
  --output /www/ai-stock-desk-dev-data/stock.mysql.jsonl.gz
```

恢复时，将连接配置指向另一个空的目标库，然后执行以下命令。

```sh
.venv/bin/python agent_cli.py database restore \
  --source /www/ai-stock-desk-dev-data/stock.mysql.jsonl.gz
```

日常 `backup` 命令也会按所选后端保存数据库。备份包可能包含业务资料及私有配置，保留在受限目录中。

## 并发与验收

MySQL 的写事务通过本项目专用锁行串行化，保留原 SQLite 写事务对记账操作的保护。导入和恢复要求目标业务表为空，写入与核对在同一事务内完成。自增序号可能在回滚时继续增长。

验收包括完整离线测试、重复初始化、双客户端写入可见性、并发记账、事务回滚、迁移主键与行数核对、备份恢复、独立数据库隔离，以及 `--no-monitor` Web 登录和只读 CLI。连接到已有库之前，先用临时 fixture 库完成这些检查。

普通离线测试使用以下命令，SQLite 模式无需安装 MySQL 驱动。

```sh
python3 -m unittest discover tests -v
```

同一套完整业务测试可显式连接第四个独立临时库。运行器核对回环地址、`stockfixture` 库名前缀、专属账号及仅限该库的权限；每个业务用例前清理业务行，结束后再次清理。必须在已验证的仅回环进程隔离下运行。

```sh
.venv/bin/python tests/mysql_business_suite.py --config /private/fixture-a.json
```

真实 MySQL 检查显式使用三个独立的临时库，库名必须以 `stockfixture` 开头、地址必须为回环，各自使用仅有该库权限的账号。命令会重建这些 fixture 库中的项目表。

```sh
.venv/bin/python tests/mysql_integration.py \
  --config-b /private/fixture-b.json \
  --config-c /private/fixture-c.json \
  --config-d /private/fixture-d.json --reset-fixtures
```

本次云端验收在 MySQL 8.0.46、Python 3.12 上完成，执行进程及其子进程受到仅允许回环地址的系统调用限制。共享库提交 `4ab148e` 的完整 SQLite 测试 159 项通过（31.826 秒），相同测试在真实 MySQL fixture 上 159 项通过（47.044 秒）；两套均为失败 0、错误 0、跳过 0。追加 TLS 名称配置后，完整离线测试为 168 项通过（29.665 秒），失败、错误、跳过仍均为 0。实际命令如下，临时绝对路径只对应本次验收实例。

```sh
env -u AI_STOCK_DB_BACKEND -u AI_STOCK_DB_CONFIG PYTHONDONTWRITEBYTECODE=1 \
  /tmp/aistock-loopback-guard/loopback_guard \
  python3 -m unittest discover tests -v

/tmp/aistock-loopback-guard/loopback_guard \
  /tmp/ai-stock-mysql-test-venv/bin/python -B tests/mysql_business_suite.py \
  --config /tmp/ai-stock-native-mysql/instance/fixture-a.json
```

迁移、备份恢复和并发专项检查另有 23 项通过，正常 Web 入口与只读 CLI 检查 19 项通过，包括外部客户端提交后 Web/CLI 立即可见。TLS 追加验收在相同临时 MySQL 上验证了严格证书校验连接、IP 与证书名分离、错误名称拒绝、错误 CA 拒绝和缺少 CA 拒绝，共 5 项通过。Web 临时进程已结束，端口已释放，完整 MySQL 测试的 fixture 业务行已清理。临时 MySQL 服务已正常关闭，`53531` 端口重绑与监听验证通过。本次没有在 MySQL 5.7 或 9.4 上实跑；MySQL 5.7 的自增计数器沿用该版本的原生重启行为。

回滚代码时使用所属提交的 `git revert`。应用仍支持原 SQLite 配置，切换连接前应核实目标数据版本和服务启动环境。
