"""Database maintenance commands must not seed a migration target."""
import contextlib
import io
import json
import unittest
from unittest.mock import MagicMock, patch

import agent_cli


class TestDatabaseCLI(unittest.TestCase):
    def invoke(self, *arguments):
        output = io.StringIO()
        with patch("sys.argv", ["agent_cli.py", "database", *arguments]), contextlib.redirect_stdout(output):
            agent_cli.main()
        return json.loads(output.getvalue())

    def test_status_checks_connection_without_initializing_data(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {"version": "5.7.fixture"}
        settings = {"host": "127.0.0.1", "port": 13306, "database": "fixture",
                    "user": "fixture_user", "password": "private-fixture-password"}
        with patch.object(agent_cli.db, "backend", return_value="mysql"), \
                patch.object(agent_cli.db, "mysql_settings", return_value=settings), \
                patch.object(agent_cli.db, "_connect", return_value=connection), \
                patch.object(agent_cli.db, "init_db") as initialize:
            result = self.invoke("status")
        initialize.assert_not_called()
        connection.close.assert_called_once_with()
        self.assertEqual(result["database"], "fixture")
        self.assertEqual(result["version"], "5.7.fixture")
        self.assertTrue(result["connected"])
        self.assertNotIn("password", result)
        self.assertNotIn("private-fixture-password", json.dumps(result))

    def test_import_does_not_seed_target_before_transfer(self):
        from core import database_transfer
        with patch.object(agent_cli.db, "init_db") as initialize, \
                patch.object(database_transfer, "import_sqlite", return_value={"total_rows": 2}) as transfer:
            result = self.invoke("import-sqlite", "--source", "/fixture/source.db")
        initialize.assert_not_called()
        transfer.assert_called_once_with("/fixture/source.db")
        self.assertEqual(result["total_rows"], 2)

    def test_restore_does_not_seed_target_before_transfer(self):
        from core import database_transfer
        with patch.object(agent_cli.db, "init_db") as initialize, \
                patch.object(database_transfer, "restore_mysql", return_value={"total_rows": 3}) as transfer:
            result = self.invoke("restore", "--source", "/fixture/backup.gz")
        initialize.assert_not_called()
        transfer.assert_called_once_with("/fixture/backup.gz")
        self.assertEqual(result["total_rows"], 3)

    def test_backup_uses_explicit_output_without_seeding(self):
        from core import database_transfer
        with patch.object(agent_cli.db, "init_db") as initialize, \
                patch.object(database_transfer, "backup_mysql", return_value={"total_rows": 4}) as transfer:
            result = self.invoke("backup", "--output", "/fixture/new-backup.gz")
        initialize.assert_not_called()
        transfer.assert_called_once_with("/fixture/new-backup.gz")
        self.assertEqual(result["total_rows"], 4)
