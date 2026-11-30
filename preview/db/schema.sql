-- 仅为独立 MySQL 预览实例新建最小只读投影；不是生产迁移脚本。
-- 名称对齐 core/db.py 与 screener.latest_candidates，MySQL 保留字 rank 需转义。
CREATE DATABASE stock_desk_preview CHARACTER SET utf8mb4;
USE stock_desk_preview;
CREATE TABLE screens (
  id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  ts DOUBLE NOT NULL,
  account VARCHAR(16) NOT NULL,
  KEY ix_screens_account_id (account,id)
) ENGINE=InnoDB;
CREATE TABLE candidates (
  screen_id BIGINT UNSIGNED NOT NULL,
  `rank` INT UNSIGNED NOT NULL,
  symbol VARCHAR(24) NOT NULL,
  name VARCHAR(80) NOT NULL,
  score DOUBLE NOT NULL,
  PRIMARY KEY (screen_id,symbol),
  KEY ix_candidates_rank (screen_id,`rank`),
  FOREIGN KEY (screen_id) REFERENCES screens(id)
) ENGINE=InnoDB;
CREATE TABLE committee_runs (
  id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  ts DOUBLE NOT NULL,
  symbol VARCHAR(24) NOT NULL,
  name VARCHAR(80) NOT NULL,
  account VARCHAR(16) NOT NULL,
  status VARCHAR(24) NOT NULL,
  error TEXT,
  KEY ix_runs_account_symbol_id (account,symbol,id)
) ENGINE=InnoDB;
