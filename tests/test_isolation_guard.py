"""Canaries are synthetic files in temporary directories, never project data."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import isolated_data
from core import config, db


class TestSandbox(unittest.TestCase):
    def test_mismatched_paths_abort_before_removing_or_rewriting_files(self):
        from test_core import Base
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for module, name, target in ((db, "DB_PATH", "stock.db"),
                                         (config, "CONFIG_PATH", "config.json"),
                                         (config, "DATA_DIR", None), (db, "DATA_DIR", None)):
                canary = d / (target or "marker")
                canary.write_bytes(b"unchanged")
                with self.subTest(name=name), patch.object(module, name, str(canary if target else d)), \
                        self.assertRaisesRegex(RuntimeError, "Unsafe test data"):
                    Base().setUp()
                self.assertEqual(canary.read_bytes(), b"unchanged")

    def test_links_in_sandbox_abort_even_if_target_name_looks_safe(self):
        with tempfile.TemporaryDirectory() as d:
            canary = Path(d) / "external"; canary.write_bytes(b"keep")
            link = isolated_data.ROOT / "isolation-test-link"
            for make_link in (lambda: link.symlink_to(canary), lambda: os.link(canary, link)):
                make_link()
                try:
                    with self.assertRaisesRegex(RuntimeError, "Unsafe test data"):
                        isolated_data.assert_safe(config, db)
                    self.assertEqual(canary.read_bytes(), b"keep")
                finally:
                    link.unlink()

    def test_format_imported_first_ignores_external_fixture(self):
        self._subprocess("import test_format_contract, test_core; test_core.Base().setUp(); "
                         "assert os.path.realpath(test_core.db.DB_PATH) != str(external/'stock.db')")

    def test_stale_application_import_refuses_to_run(self):
        self._subprocess("from core import agent;\ntry: import test_core\n"
                         "except RuntimeError as exc: assert 'Unsafe test data' in str(exc)\n"
                         "else: raise AssertionError('stale application path accepted')")

    def test_data_directory_cannot_be_used_as_temp_parent(self):
        self._subprocess("try: import test_core\n"
                         "except RuntimeError as exc: assert 'Unsafe test data' in str(exc)\n"
                         "else: raise AssertionError('test sandbox created in application data')",
                         temp_inside=True)

    def _subprocess(self, code, temp_inside=False):
        tests = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as d:
            external = Path(d)
            for name in ("stock.db", "config.json"):
                (external / name).write_bytes(b"unchanged")
            script = ("import os, sys; from pathlib import Path; "
                      "external=Path(os.environ['AI_STOCK_DATA_DIR'])\n" + code)
            env = {**os.environ, "AI_STOCK_DATA_DIR": d, "PYTHONPATH": str(tests)}
            if temp_inside:
                env["TMPDIR"] = d
            proc = subprocess.run([sys.executable, "-c", script], cwd=tests.parent,
                                  env=env,
                                  capture_output=True, text=True, timeout=20)
            self.assertEqual((external / "stock.db").read_bytes(), b"unchanged")
            self.assertEqual((external / "config.json").read_bytes(), b"unchanged")
            self.assertEqual(proc.returncode, 0, proc.stderr)
