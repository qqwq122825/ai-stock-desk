-- 纯演示样本；不代表真实行情、审核结果、持仓或任何投资建议。
USE stock_desk_preview;
START TRANSACTION;
INSERT INTO screens(id,ts,account) VALUES
  (10,1795763100,'paper'),(20,1796022480,'paper'),(30,1796022600,'live');
INSERT INTO candidates(screen_id,`rank`,symbol,name,score) VALUES
  (10,1,'demo0000','旧批次样本',5.0),
  (20,1,'demo0001','晨光样本',8.5),
  (20,2,'demo0002','星河样本',8.0),
  (20,3,'demo0003','云帆样本',7.5),
  (20,4,'demo0004','青岳样本',7.0),
  (20,5,'demo0005','松石样本',6.5),
  (30,1,'demo9900','非模拟盘隔离样本',9.9);
INSERT INTO committee_runs(id,ts,symbol,name,account,status,error) VALUES
  (100,1795763300,'demo0001','晨光样本','paper','error','历史模拟故障，不应覆盖较新结论'),
  (101,1796022600,'demo0001','晨光样本','paper','approved',NULL),
  (102,1796022700,'demo0002','星河样本','paper','running',NULL),
  (103,1796022800,'demo0003','云帆样本','paper','error','演示故障：请求超时，未生成有效结论'),
  (104,1796022900,'demo0004','青岳样本','paper','rejected',NULL),
  (105,1796023000,'demo0001','同代码跨账户隔离样本','live','error','非模拟盘，不应返回');
COMMIT;
