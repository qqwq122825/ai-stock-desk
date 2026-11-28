"""Offline regression tests for backend selection, SQL compatibility and locks."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from core import db, mysql_storage


class TestMySQLSettings(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="stock_mysql_settings_")
        self.addCleanup(self.directory.cleanup)
        self.filename = Path(self.directory.name) / "mysql.json"
        self.config = {"host": "127.0.0.1", "port": 13306, "database": "stock_dev",
                       "user": "stock_dev", "password": "fixture-password"}
        self.env = patch.dict(os.environ, {"AI_STOCK_DB_BACKEND": "mysql",
                                          "AI_STOCK_DB_CONFIG": str(self.filename)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def save(self):
        self.filename.write_text(json.dumps(self.config), encoding="utf-8")
        self.filename.chmod(0o600)

    def test_private_json_and_relative_password_file(self):
        self.config.pop("password")
        self.config["password_file"] = "password"
        password_file = self.filename.parent / "password"
        password_file.write_text(" fixture-password \n", encoding="utf-8")
        password_file.chmod(0o600)
        self.save()
        options = db.mysql_settings()
        self.assertEqual(options["password"], " fixture-password ")
        self.assertEqual(options["port"], 13306)
        self.assertEqual(options["charset"], "utf8mb4")
        self.assertTrue(options["autocommit"])

    def test_missing_configuration_never_opens_sqlite(self):
        with patch("core.db.sqlite3.connect") as sqlite_connect:
            with self.assertRaisesRegex(ValueError, "Cannot read"):
                db._connect()
        sqlite_connect.assert_not_called()

    def test_mysql_failure_never_falls_back(self):
        with patch.object(mysql_storage, "connect", side_effect=RuntimeError("fixture connection failure")), \
                patch("core.db.sqlite3.connect") as sqlite_connect:
            with self.assertRaisesRegex(RuntimeError, "fixture connection failure"):
                db._connect()
        sqlite_connect.assert_not_called()

    def test_unknown_backend_is_an_error(self):
        with patch.dict(os.environ, {"AI_STOCK_DB_BACKEND": "mysl"}):
            with self.assertRaisesRegex(ValueError, "sqlite or mysql"):
                db._connect()

    def test_invalid_settings_do_not_expose_password(self):
        for field, value in (("port", True), ("port", 0), ("host", "mysql://fixture-password@host"),
                             ("database", ""), ("read_timeout", -1), ("unknown", "fixture-password")):
            with self.subTest(field=field, value=value):
                self.config = {"host": "127.0.0.1", "database": "stock_dev",
                               "user": "stock_dev", "password": "fixture-password"}
                self.config[field] = value
                self.save()
                with self.assertRaises(ValueError) as error:
                    db.mysql_settings()
                self.assertNotIn("fixture-password", str(error.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_shared_credential_files_are_rejected(self):
        self.save()
        self.filename.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "0600"):
            db.mysql_settings()

    def test_exactly_one_password_source(self):
        self.config["password_file"] = "password"
        self.save()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            db.mysql_settings()


class TestMySQLSQL(unittest.TestCase):
    def test_placeholders_leave_strings_and_comments_opaque(self):
        sql = "SELECT '?%''x', \"?%\", `?%`, trigger FROM decisions -- ?%\nWHERE id=? /* ?% */"
        translated = mysql_storage.translate_sql(sql, parameters=True)
        self.assertEqual(translated,
                         "SELECT '?%%''x', \"?%%\", `?%%`, `trigger` FROM decisions -- ?%%\n"
                         "WHERE id=%s /* ?%% */")

    def test_literal_percent_without_parameters_is_unchanged(self):
        self.assertEqual(mysql_storage.translate_sql("SELECT * FROM messages WHERE title LIKE 'test%'"),
                         "SELECT * FROM messages WHERE title LIKE 'test%'")

    def test_reserved_identifiers_and_primary_key_keyword(self):
        translated = mysql_storage.translate_sql("SELECT rank,trigger,key FROM candidates WHERE rank<=?", True)
        self.assertEqual(translated, "SELECT `rank`,`trigger`,`key` FROM candidates WHERE `rank`<=%s")
        self.assertIn("PRIMARY KEY", mysql_storage.translate_sql("CREATE TABLE x (key TEXT PRIMARY KEY)"))

    def test_replace_ignore_and_scalar_max(self):
        translated = mysql_storage.translate_sql("INSERT OR REPLACE INTO quotes VALUES(?,?,?,?)", True)
        self.assertTrue(translated.startswith("REPLACE"))
        self.assertNotIn("OR REPLACE", translated)
        self.assertIn("INSERT  IGNORE", mysql_storage.translate_sql("INSERT OR IGNORE INTO news_pushed VALUES(?,?)", True))
        self.assertEqual(mysql_storage.translate_sql("SELECT MAX(ts),MAX(COALESCE(peak_price,0),?) FROM positions", True),
                         "SELECT MAX(ts),GREATEST(COALESCE(peak_price,0),%s) FROM positions")
        self.assertEqual(mysql_storage.translate_sql("SELECT 'MAX(a,b)',MAX(ts) FROM trades"),
                         "SELECT 'MAX(a,b)',MAX(ts) FROM trades")

    def test_unterminated_sql_is_rejected(self):
        for sql in ("SELECT 'unterminated", "SELECT /* unterminated"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                mysql_storage.translate_sql(sql)

    def test_omitted_json_default_is_supplied(self):
        translated = mysql_storage.translate_sql("INSERT INTO rules(symbol,params) VALUES(?,?)", True)
        self.assertEqual(translated,
                         "INSERT INTO rules(symbol,params,`state`) VALUES(%s,%s,'{}')")

    def test_json_defaults_support_multiple_rows_and_nested_expressions(self):
        translated = mysql_storage.translate_sql(
            "INSERT OR IGNORE INTO plans(account,status) VALUES(?,COALESCE(?, 'active')),(?,'active')", True)
        self.assertEqual(translated,
                         "INSERT  IGNORE INTO plans(account,status,`checks`) "
                         "VALUES(%s,COALESCE(%s, 'active'),'{}'),(%s,'active','{}')")

    def test_explicit_null_and_explicit_json_are_preserved(self):
        for value in ("NULL", "?"):
            with self.subTest(value=value):
                sql = "INSERT INTO plans(account,checks) VALUES(?," + value + ")"
                self.assertEqual(mysql_storage.translate_sql(sql, True), sql.replace("?", "%s"))

    def test_unsupported_omitted_json_default_insert_fails_clearly(self):
        with self.assertRaisesRegex(ValueError, "explicit VALUES"):
            mysql_storage.translate_sql("INSERT INTO rules(symbol) SELECT symbol FROM watchlist")

    def test_large_json_is_bound_without_truncation(self):
        value = json.dumps({"fixture": "数据" * 10000}, ensure_ascii=False)
        cursor = MagicMock()
        cursor.description = None
        raw = MagicMock()
        raw.cursor.return_value.__enter__.return_value = cursor
        connection = mysql_storage.Connection(raw)
        connection.execute("INSERT INTO plans(account,checks) VALUES(?,?)", ("paper", value))
        cursor.execute.assert_called_once_with("INSERT INTO plans(account,checks) VALUES(%s,%s)",
                                               ("paper", value))

    def test_schema_retains_tables_keys_indexes_and_old_columns(self):
        definitions, indexes = mysql_storage.schema_definitions(db.SCHEMA)
        tables = dict(definitions)
        self.assertEqual(len(tables), 19)
        self.assertEqual(len(indexes), 5)
        self.assertIn("`trigger` LONGTEXT", tables["decisions"])
        self.assertIn("`rank` BIGINT", tables["candidates"])
        self.assertIn("`key` VARCHAR(512)", tables["news_pushed"])
        self.assertIn("AUTO_INCREMENT", tables["trades"])
        self.assertIn("`account` VARCHAR(64) DEFAULT 'paper'", tables["screens"])
        self.assertIn("`style` VARCHAR(64) DEFAULT 'swing'", tables["plans"])
        self.assertIn("`checks` LONGTEXT", tables["plans"])
        self.assertIn("`state` LONGTEXT", tables["rules"])
        self.assertNotIn("VARCHAR(8192)", "\n".join(tables.values()))
        for statement in tables.values():
            self.assertIn("ENGINE=InnoDB", statement)
            self.assertIn("utf8mb4_bin", statement)
            self.assertNotIn("AUTOINCREMENT", statement)
            self.assertNotIn("0900", statement)

    def test_connection_keeps_existing_sql_mode_and_enables_strict_writes(self):
        raw = MagicMock()
        cursor = raw.cursor.return_value.__enter__.return_value
        driver = SimpleNamespace(connect=Mock(return_value=raw),
                                 cursors=SimpleNamespace(DictCursor=object()))
        with patch.object(mysql_storage, "settings", return_value={}), \
                patch.dict(sys.modules, {"pymysql": driver}):
            connection = mysql_storage.connect()
        self.assertIs(connection.raw_connection, raw)
        mode_statement = cursor.execute.call_args_list[0].args[0]
        self.assertIn("@@sql_mode", mode_statement)
        self.assertIn("NO_BACKSLASH_ESCAPES", mode_statement)
        self.assertIn("STRICT_TRANS_TABLES", mode_statement)
        self.assertIn("NO_AUTO_VALUE_ON_ZERO", mode_statement)

    def test_missing_driver_names_the_existing_requirements_file(self):
        with patch.object(mysql_storage, "settings", return_value={}), \
                patch.dict(sys.modules, {"pymysql": None}):
            with self.assertRaisesRegex(RuntimeError, "install requirements.txt"):
                mysql_storage.connect()


class TestDatabaseTransactions(unittest.TestCase):
    def test_mysql_writer_lock_precedes_reads_and_commits(self):
        connection = Mock()
        with patch.object(db, "backend", return_value="mysql"), \
                patch.object(db, "_connect", return_value=connection):
            with db.tx() as current:
                current.execute("SELECT cash FROM accounts")
        self.assertEqual(connection.method_calls,
                         [unittest.mock.call.begin_write(),
                          unittest.mock.call.execute("SELECT cash FROM accounts"),
                          unittest.mock.call.commit(), unittest.mock.call.close()])

    def test_mysql_exception_rolls_back_and_closes(self):
        connection = Mock()
        with patch.object(db, "backend", return_value="mysql"), \
                patch.object(db, "_connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                with db.tx():
                    raise RuntimeError("fixture failure")
        connection.rollback.assert_called_once_with()
        connection.commit.assert_not_called()
        connection.close.assert_called_once_with()

    def test_mysql_run_uses_the_same_write_lock(self):
        connection = Mock()
        connection.execute.return_value.lastrowid = 9
        with patch.object(db, "backend", return_value="mysql"), \
                patch.object(db, "_connect", return_value=connection):
            self.assertEqual(db.run("UPDATE accounts SET cash=?", (1,)), 9)
        connection.begin_write.assert_called_once_with()
        connection.commit.assert_called_once_with()

    def test_schema_only_sqlite_initialization_keeps_business_tables_empty(self):
        with tempfile.TemporaryDirectory(prefix="stock_sqlite_schema_") as directory:
            filename = os.path.join(directory, "stock.db")
            with patch.object(db, "backend", return_value="sqlite"), \
                    patch.object(db, "DATA_DIR", directory), patch.object(db, "DB_PATH", filename):
                db.init_db(seed=False)
                with sqlite3.connect(filename) as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
                    self.assertIn("account", [row[1] for row in connection.execute("PRAGMA table_info(screens)")])
                    self.assertIn("style", [row[1] for row in connection.execute("PRAGMA table_info(plans)")])


if __name__ == "__main__":
    unittest.main()
