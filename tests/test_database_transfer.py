"""Database transfer regressions using private files and an in-process SQL fixture."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
import gzip
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
import zipfile

from core import database_transfer as transfer
from core import housekeeping

_SCHEMA = """
CREATE TABLE accounts(id TEXT PRIMARY KEY, name TEXT, cash REAL);
CREATE TABLE trades(id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, note TEXT, raw BLOB);
"""


class FixtureCursor:
    def __init__(self, raw, dictionary=False):
        self.raw = raw
        self.cursor = raw.connection.cursor()
        self.virtual = None
        self.offset = 0
        self.description = None
        self.dictionary = dictionary

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.cursor.close()

    def _result(self, columns, rows):
        self.description = [(column,) for column in columns]
        self.virtual = rows
        self.offset = 0

    def execute(self, statement, args=()):
        if statement == "SHOW VARIABLES LIKE 'information_schema_stats_expiry'":
            self._result(["Variable_name", "Value"], [])
            return
        if statement.startswith("SET TRANSACTION"):
            return
        if statement.startswith("START TRANSACTION"):
            self.raw.connection.execute("BEGIN")
            return
        if "FROM information_schema.tables" in statement:
            names = self.raw.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            rows = []
            for (name,) in names:
                definition = self.raw.connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
                sequence = self.raw.connection.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (name,)).fetchone()
                next_id = (sequence[0] + 1 if sequence else 1) if "AUTOINCREMENT" in definition else None
                rows.append((name, "BASE TABLE", "InnoDB", next_id))
            self._result(["name", "kind", "engine", "next_id"], rows)
            return
        if statement.startswith("SHOW COLUMNS FROM "):
            name = statement.split("`")[1]
            fields = self.raw.connection.execute("PRAGMA table_info(`" + name + "`)").fetchall()
            definition = self.raw.connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
            rows = [(field[1], "auto_increment" if field[5] and "AUTOINCREMENT" in definition else "") for field in fields]
            self._result(["Field", "Extra"], rows)
            return
        if statement.startswith("SHOW INDEX FROM "):
            name = statement.split("`")[1]
            fields = self.raw.connection.execute("PRAGMA table_info(`" + name + "`)").fetchall()
            self._result(["Column_name", "Seq_in_index"], [(field[1], field[5]) for field in fields if field[5]])
            return
        self.cursor.execute(statement.replace("%s", "?"), args)
        self.description = self.cursor.description
        self.virtual = None

    def executemany(self, statement, rows):
        self.cursor.executemany(statement.replace("%s", "?"), rows)

    def fetchall(self):
        if self.virtual is None:
            result = self.cursor.fetchall()
        else:
            result = self.virtual[self.offset:]
            self.offset = len(self.virtual)
        if self.dictionary:
            columns = [item[0] for item in self.description]
            return [dict(zip(columns, row)) for row in result]
        return result

    def fetchmany(self, count):
        if self.virtual is None:
            result = self.cursor.fetchmany(count)
        else:
            result = self.virtual[self.offset:self.offset + count]
            self.offset += len(result)
        if self.dictionary:
            columns = [item[0] for item in self.description]
            return [dict(zip(columns, row)) for row in result]
        return result


class FixtureConnection:
    def __init__(self, path):
        self.connection = sqlite3.connect(path, isolation_level=None)
        self.connection.executescript(_SCHEMA)
        self.raw_connection = self

    def cursor(self, cursor_class=None):
        return FixtureCursor(self, dictionary=cursor_class is None)

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.rollback()

    @contextmanager
    def transaction(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()


class DatabaseTransferTests(unittest.TestCase):
    def setUp(self):
        # The SQL fixture only needs a streaming-cursor marker. Keep these
        # SQLite-backed tests runnable without the optional MySQL dependency.
        if importlib.util.find_spec("pymysql") is None:
            pymysql = ModuleType("pymysql")
            cursors = ModuleType("pymysql.cursors")
            cursors.SSCursor = type("FixtureStreamingCursor", (), {})
            pymysql.cursors = cursors
            modules = patch.dict(sys.modules, {"pymysql": pymysql, "pymysql.cursors": cursors})
            modules.start()
            self.addCleanup(modules.stop)
        self.temporary = tempfile.TemporaryDirectory(prefix="database-transfer-fixture-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.target = FixtureConnection(self.root / "target.db")
        self.addCleanup(self.target.connection.close)
        self.patches = [
            patch.object(transfer.db, "backend", return_value="mysql", create=True),
            patch.object(transfer.db, "init_db", create=True),
            patch.object(transfer.db, "tx", self.target.transaction),
            patch.object(transfer.db, "_connect", return_value=self.target),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.source = self.root / "source.db"
        with sqlite3.connect(self.source) as connection:
            connection.executescript(_SCHEMA)
            connection.execute("INSERT INTO accounts VALUES(?,?,?)", ("paper", "模拟盘🌱", 12345.67))
            connection.execute("INSERT INTO trades VALUES(?,?,?,?)", (12, "sz000001", "含引号 ' 与换行\n及百分号 %", b"\x00\xff"))
            connection.execute("INSERT INTO trades VALUES(?,?,?,?)", (90, "sz000001", "deleted fixture", None))
            connection.execute("DELETE FROM trades WHERE id=90")

    def test_import_preserves_contents_source_and_autoincrement_high_watermark(self):
        source_bytes = self.source.read_bytes()
        result = transfer.import_sqlite(self.source)
        self.assertEqual(result, {"tables": {"accounts": 1, "trades": 1}, "total_rows": 2})
        self.assertEqual(self.source.read_bytes(), source_bytes)
        self.assertEqual(self.target.connection.execute("SELECT name,cash FROM accounts").fetchone(), ("模拟盘🌱", 12345.67))
        row = self.target.connection.execute("SELECT id,note,raw FROM trades").fetchone()
        self.assertEqual(row, (12, "含引号 ' 与换行\n及百分号 %", b"\x00\xff"))
        cursor = self.target.connection.execute("INSERT INTO trades(symbol) VALUES('sh600000')")
        self.assertGreater(cursor.lastrowid, 90)
        transfer.db.init_db.assert_called_once_with(seed=False)

    def test_explicit_zero_auto_increment_id_is_preserved(self):
        with sqlite3.connect(self.source) as connection:
            connection.execute("INSERT INTO trades(id,note) VALUES(0,'zero fixture')")
        self.assertEqual(transfer.import_sqlite(self.source)["total_rows"], 3)
        self.assertEqual(self.target.connection.execute("SELECT id,note FROM trades WHERE id=0").fetchone(), (0, "zero fixture"))

    def test_nonempty_target_is_rejected_without_changes(self):
        self.target.connection.execute("INSERT INTO accounts VALUES('existing','fixture',42)")
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            transfer.import_sqlite(self.source)
        self.assertEqual(self.target.connection.execute("SELECT * FROM accounts").fetchall(), [("existing", "fixture", 42.0)])
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)

    def test_failed_import_rolls_back_all_rows_and_can_be_retried(self):
        insert = transfer._insert_batch
        def fail_second_table(connection, table, rows):
            if table["name"] == "trades":
                raise RuntimeError("fixture failure")
            return insert(connection, table, rows)
        with patch.object(transfer, "_insert_batch", side_effect=fail_second_table):
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                transfer.import_sqlite(self.source)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
        self.assertEqual(transfer.import_sqlite(self.source)["total_rows"], 2)

    def test_sqlite_snapshot_failure_closes_both_connections_before_initializing_target(self):
        source_connection = Mock()
        snapshot_connection = Mock()
        source_connection.backup.side_effect = RuntimeError("fixture snapshot failure")
        with patch.object(transfer.sqlite3, "connect", side_effect=[source_connection, snapshot_connection]):
            with self.assertRaisesRegex(RuntimeError, "fixture snapshot failure"):
                transfer.import_sqlite(self.source)
        source_connection.close.assert_called_once_with()
        snapshot_connection.close.assert_called_once_with()
        transfer.db.init_db.assert_not_called()

    def test_backup_restore_roundtrip_and_private_permissions(self):
        transfer.import_sqlite(self.source)
        output = self.root / "snapshot.jsonl.gz"
        counts = transfer.backup_mysql(output)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        with gzip.open(output, "rt", encoding="utf-8") as stream:
            header = json.loads(stream.readline())
        self.assertEqual(header["format"], "ai-stock-desk-mysql")
        self.target.connection.execute("DELETE FROM accounts")
        self.target.connection.execute("DELETE FROM trades")
        self.assertEqual(transfer.restore_mysql(output), counts)
        self.assertEqual(self.target.connection.execute("SELECT name FROM accounts").fetchone()[0], "模拟盘🌱")
        self.assertEqual(self.target.connection.execute("SELECT raw FROM trades").fetchone()[0], b"\x00\xff")
        cursor = self.target.connection.execute("INSERT INTO trades(symbol) VALUES('sh600000')")
        self.assertGreater(cursor.lastrowid, 90)

    def test_existing_backup_is_never_overwritten(self):
        output = self.root / "existing.gz"
        output.write_bytes(b"existing fixture")
        with self.assertRaises(FileExistsError):
            transfer.backup_mysql(output)
        self.assertEqual(output.read_bytes(), b"existing fixture")

    def test_empty_database_backup_is_restorable(self):
        self.target.connection.execute("DROP TABLE accounts")
        self.target.connection.execute("DROP TABLE trades")
        output = self.root / "empty.gz"
        self.assertEqual(transfer.backup_mysql(output), {"tables": {}, "total_rows": 0})
        self.assertEqual(transfer.restore_mysql(output), {"tables": {}, "total_rows": 0})

    def test_backup_failure_publishes_no_partial_file_and_can_be_retried(self):
        transfer.import_sqlite(self.source)
        output = self.root / "snapshot.gz"
        with patch.object(transfer, "_mysql_rows", side_effect=RuntimeError("fixture read failure")):
            with self.assertRaisesRegex(RuntimeError, "fixture read failure"):
                transfer.backup_mysql(output)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(".mysql-backup-*")), [])
        self.assertEqual(transfer.backup_mysql(output)["total_rows"], 2)

    def test_source_schema_mismatch_is_rejected_before_writing(self):
        with sqlite3.connect(self.source) as connection:
            connection.execute("ALTER TABLE trades ADD COLUMN unknown_payload TEXT")
        with self.assertRaisesRegex(ValueError, "表结构不兼容"):
            transfer.import_sqlite(self.source)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)

    def test_legacy_sqlite_missing_json_default_column_gets_compatible_default(self):
        with sqlite3.connect(self.source) as connection:
            connection.execute("CREATE TABLE rules(id INTEGER PRIMARY KEY AUTOINCREMENT,type TEXT)")
            connection.execute("INSERT INTO rules(type) VALUES('price_above')")
        self.target.connection.execute("CREATE TABLE rules(id INTEGER PRIMARY KEY AUTOINCREMENT,type TEXT,state TEXT)")
        transfer.import_sqlite(self.source)
        self.assertEqual(self.target.connection.execute("SELECT state FROM rules").fetchone()[0], "{}")

    def test_corrupt_restore_rolls_back_before_commit(self):
        transfer.import_sqlite(self.source)
        output = self.root / "snapshot.gz"
        transfer.backup_mysql(output)
        with gzip.open(output, "rt", encoding="utf-8") as stream:
            records = [json.loads(line) for line in stream]
        for record in records:
            if record.get("kind") == "row" and record["table"] == "trades":
                record["values"][2] = "corrupt fixture"
        with gzip.open(output, "wt", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record) + "\n")
        self.target.connection.execute("DELETE FROM accounts")
        self.target.connection.execute("DELETE FROM trades")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            transfer.restore_mysql(output)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)

    def test_truncated_restore_is_not_committed(self):
        transfer.import_sqlite(self.source)
        output = self.root / "snapshot.gz"
        transfer.backup_mysql(output)
        output.write_bytes(output.read_bytes()[:-8])
        self.target.connection.execute("DELETE FROM accounts")
        self.target.connection.execute("DELETE FROM trades")
        with self.assertRaises((EOFError, ValueError)):
            transfer.restore_mysql(output)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)

    def test_nonempty_restore_is_rejected(self):
        transfer.import_sqlite(self.source)
        output = self.root / "snapshot.gz"
        transfer.backup_mysql(output)
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            transfer.restore_mysql(output)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 1)

    def test_fields_with_precision_and_binary_roundtrip(self):
        values = [None, "Unicode 🌱", 2 ** 63 - 1, 1.25, b"\x00\xff", Decimal("1234567890.123400"),
                  datetime(2026, 11, 28, 12, 30, 4), date(2026, 11, 28), time(12, 30, 4)]
        self.assertEqual([transfer._decode_value(value) for value in transfer._encoded_row(values)], values)

    def test_transfer_requires_mysql_and_existing_sqlite_source(self):
        with patch.object(transfer.db, "backend", return_value="sqlite"):
            with self.assertRaisesRegex(ValueError, "MySQL"):
                transfer.import_sqlite(self.source)
        with self.assertRaises(FileNotFoundError):
            transfer.import_sqlite(self.root / "missing.db")
        self.assertFalse((self.root / "missing.db").exists())

    def test_housekeeping_sqlite_backup_remains_a_readable_database(self):
        data = self.root / "data"
        data.mkdir()
        source = data / "stock.db"
        source.write_bytes(self.source.read_bytes())
        with patch.object(housekeeping, "DATA_DIR", str(data)), patch.object(
                housekeeping, "BACKUP_DIR", str(data / "backups")), patch.object(
                housekeeping, "_hk", return_value=(7, 0, 0)), patch.object(transfer.db, "backend", return_value="sqlite"):
            result = housekeeping.backup()
        with zipfile.ZipFile(result["path"]) as archive:
            self.assertIn("stock.db", archive.namelist())
            restored = self.root / "sqlite-restored.db"
            restored.write_bytes(archive.read("stock.db"))
        with sqlite3.connect(restored) as connection:
            self.assertEqual(connection.execute("SELECT name FROM accounts").fetchone()[0], "模拟盘🌱")

    def test_housekeeping_mysql_uses_mysql_snapshot_even_with_stale_sqlite_file(self):
        data = self.root / "data"
        data.mkdir()
        (data / "stock.db").write_bytes(b"stale SQLite fixture")
        def backup_fixture(path):
            Path(path).write_bytes(b"mysql fixture snapshot")
        with patch.object(housekeeping, "DATA_DIR", str(data)), patch.object(
                housekeeping, "BACKUP_DIR", str(data / "backups")), patch.object(
                housekeeping, "_hk", return_value=(7, 0, 0)), patch.object(
                transfer, "backup_mysql", side_effect=backup_fixture) as backup:
            result = housekeeping.backup()
        backup.assert_called_once()
        with zipfile.ZipFile(result["path"]) as archive:
            self.assertNotIn("stock.db", archive.namelist())
            self.assertEqual(archive.read("stock.mysql.jsonl.gz"), b"mysql fixture snapshot")

    def test_concurrent_daily_backups_use_separate_private_archives(self):
        data = self.root / "data"
        data.mkdir()
        (data / "stock.db").write_bytes(self.source.read_bytes())
        backup_dir = data / "backups"
        backup_dir.mkdir()
        for day in range(1, 9):
            (backup_dir / ("stock-202601%02d.zip" % day)).write_bytes(b"old private fixture")
        barrier = threading.Barrier(2)
        retention_barrier = threading.Barrier(2)
        actual_zip = zipfile.ZipFile
        actual_listdir = os.listdir
        temporary_names = []
        def shared_retention_list(path):
            names = actual_listdir(path)
            if Path(path) == backup_dir:
                retention_barrier.wait(timeout=10)
            return names
        def private_zip(archive_file, *args, **kwargs):
            self.assertEqual(os.fstat(archive_file.fileno()).st_mode & 0o777, 0o600)
            temporary_names.append(archive_file.name)
            barrier.wait(timeout=10)
            return actual_zip(archive_file, *args, **kwargs)
        with patch.object(housekeeping, "DATA_DIR", str(data)), patch.object(
                housekeeping, "BACKUP_DIR", str(data / "backups")), patch.object(
                housekeeping, "_hk", return_value=(7, 0, 0)), patch.object(
                transfer.db, "backend", return_value="sqlite"), patch.object(
                housekeeping.zipfile, "ZipFile", side_effect=private_zip), patch.object(
                housekeeping.os, "listdir", side_effect=shared_retention_list):
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: housekeeping.backup(now=1795852800), range(2)))
        self.assertEqual(len(set(temporary_names)), 2)
        self.assertEqual(results[0]["path"], results[1]["path"])
        with actual_zip(results[0]["path"]) as archive:
            self.assertIn("stock.db", archive.namelist())
        self.assertEqual(list((data / "backups").glob("*.part")), [])
        self.assertEqual(len(list(backup_dir.glob("stock-*.zip"))), 7)
