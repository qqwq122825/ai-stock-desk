-- sandbox.py 在同一隔离实例中已用随机密码创建本地账户。
GRANT SELECT ON stock_desk_preview.screens TO 'stock_preview_ro'@'localhost';
GRANT SELECT ON stock_desk_preview.candidates TO 'stock_preview_ro'@'localhost';
GRANT SELECT ON stock_desk_preview.committee_runs TO 'stock_preview_ro'@'localhost';
