"""Offline contract & HTTP tests. No model, external network or database required."""
import json
import tempfile
import threading
import unittest
from decimal import Decimal
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, Mock

from preview.api.repository import Repository, connection_factory, safe_error
from preview.api.server import Handler


class ReadModelTests(unittest.TestCase):
    def rows(self, *values):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = list(values)
        repo = Repository(lambda: conn)
        return repo, conn, cursor

    def test_no_or_empty_screen(self):
        self.assertEqual(self.rows()[0].candidates(), {"as_of": None, "items": []})
        self.assertEqual(self.rows({"screen_ts": 0, "symbol": None})[0].candidates(),
                         {"as_of": "1970-01-01T08:00:00+08:00", "items": []})

    def test_projection(self):
        repo, conn, _ = self.rows({"screen_ts": 0, "symbol": "demo", "name": "样本", "rank": 2,
                                  "score": Decimal("9.0"), "review_id": 7, "status": "running"})
        self.assertEqual(repo.candidates()["items"], [{"symbol": "demo", "name": "样本",
                          "rank": 2, "score": 9.0, "review": {"id": 7, "status": "running"}}])
        conn.close.assert_called_once()

    def test_review_detail(self):
        repo, _, cur = self.rows({"id": 3, "symbol": "demo", "name": "样本", "status": "error",
                                 "error": "HTTP Error 429: Too Many Requests private_string"})
        self.assertEqual(repo.review(3)["error"], "HTTP 429：服务限流")
        sql, params = cur.execute.call_args.args
        self.assertIn("account='paper'", sql)
        self.assertEqual(params, (3,))
        self.assertIsNone(self.rows()[0].review(15))

    def test_redaction(self):
        self.assertNotIn("private_trace", safe_error("private_trace"))
        self.assertIsNone(safe_error(None))

    def test_connection_fails_closed(self):
        for env in ({}, {"PREVIEW_DB_SOCKET": "relative.sock", "PREVIEW_DB_PASSWORD": "x"},
                    {"PREVIEW_DB_SOCKET": "/demo.sock", "PREVIEW_DB_PASSWORD": "x",
                     "PREVIEW_DB_NAME": "some_other_database"},
                    {"PREVIEW_DB_SOCKET": "/demo.sock", "PREVIEW_DB_PASSWORD": "x",
                     "PREVIEW_DB_USER": "root"}):
            with self.assertRaises(ValueError):
                connection_factory(env)


class QuietHandler(Handler):
    def log_message(self, fmt, *args):
        pass


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        dist = Path(cls.tmp.name) / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("TEST_VUE")
        (dist / "assets/main-demo.js").write_text("TEST_JS")
        (dist.parent / "not-public").write_text("private")
        (dist / "assets/no.js").symlink_to(dist.parent / "not-public")
        cls.repo = Mock()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
            partial(QuietHandler, repository=cls.repo, dist=dist))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()
        cls.tmp.cleanup()

    def get(self, route, method="GET", headers=None):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request(method, route, headers=headers or {})
            r = conn.getresponse()
            return r.status, r.read().decode()
        finally:
            conn.close()

    def test_candidate_payload_and_health(self):
        self.repo.candidates.return_value = {"as_of": None, "items": []}
        self.repo.health.return_value = {"ok": True, "database": "mysql", "account": "paper"}
        self.assertEqual(json.loads(self.get("/api/v1/candidates?account=paper")[1])["items"], [])
        self.assertTrue(json.loads(self.get("/api/v1/health")[1])["ok"])

    def test_restrict_input(self):
        for route in ("/api/v1/candidates?account=live", "/api/v1/reviews/3?account=live",
                      "/api/v1/candidates?account=paper&account=live"):
            self.assertEqual(self.get(route)[0], 400)
        self.assertEqual(self.get("/api/v1/health", headers={"Host":"remote.invalid"})[0], 400)
        self.assertEqual(self.get("/api/v1/reviews/not-an-id")[0], 404)

    def test_read_only(self):
        for method in ("POST","PUT","PATCH","DELETE"):
            self.assertEqual(self.get("/api/committee/retry", method=method)[0], 405)

    def test_static_and_path_containment(self):
        self.assertEqual(self.get("/"), (200, "TEST_VUE"))
        self.assertEqual(self.get("/assets/main-demo.js"), (200, "TEST_JS"))
        for path in ("/not-public", "/assets/../not-public", "/assets/%2e%2e%2fnot-public", "/assets/no.js"):
            self.assertEqual(self.get(path)[0], 404)

    def test_db_down_is_not_empty_pool(self):
        self.repo.candidates.side_effect = RuntimeError("private_fixture")
        try:
            code, text = self.get("/api/v1/candidates")
            self.assertEqual(code, 503)
            self.assertNotIn("private_fixture", text)
        finally:
            self.repo.candidates.side_effect = None


if __name__ == "__main__":
    unittest.main()
