"""Exercise the production Handler using a fresh local session, never app.main or a real DB."""
import contextlib
import http.client
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestVueStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.resources = contextlib.ExitStack()
        cls.addClassCleanup(cls.resources.close)
        tmp = cls.resources.enter_context(tempfile.TemporaryDirectory())
        cls.password = secrets.token_urlsafe()
        # Only start the HTTP handler. Neither DB initialization nor workers are needed.
        startup = (
            "from app import ThreadingHTTPServer, Handler\n"
            "with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as s:\n"
            "    print(s.server_port, flush=True)\n"
            "    s.serve_forever()"
        )
        p = cls.resources.enter_context(subprocess.Popen(
            [sys.executable, "-u", "-c", startup], cwd=str(ROOT),
            env={**os.environ, "AI_STOCK_PASSWORD": cls.password, "AI_STOCK_DATA_DIR": tmp},
            stdout=subprocess.PIPE, text=True,
        ))
        cls.resources.callback(p.terminate)
        cls.port = int(p.stdout.readline())

    def request(self, method, path, *, cookie="", body=None):
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as c:
            headers = {"Cookie": cookie} if cookie else {}
            if body is not None:
                headers["Content-Type"] = "application/json"
            c.request(method, path, json.dumps(body) if body is not None else None, headers=headers)
            response = c.getresponse()
            return response.status, response.headers, response.read()

    def login(self):
        status, headers, _ = self.request("POST", "/api/login", body={"password": self.password})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_anonymous_entry_assets_and_old_session_gate(self):
        for path in ("/v2", "/v2/", "/v2/v2-app.js", "/v2/v2-app.css", "/v2/echarts.min.js"):
            with self.subTest(path=path):
                st, h, _ = self.request("GET", path)
                self.assertEqual((st, h.get("Location")), (302, "/login?next=v2"))
        st, h, _ = self.request("GET", "/")
        self.assertEqual((st, h.get("Location")), (302, "/login"))
        st, _, b = self.request("GET", "/api/committee")
        self.assertEqual(st, 401)
        self.assertTrue(json.loads(b)["login"])

    def test_existing_session_opens_both_pages_and_all_bundled_assets(self):
        c = self.login()
        st, h, _ = self.request("GET", "/v2", cookie=c)
        self.assertEqual((st, h.get("Location")), (302, "/v2/"))
        st, h, html = self.request("GET", "/v2/", cookie=c)
        self.assertEqual((st, h.get_content_type()), (200, "text/html"))
        self.assertIn(b'id="app"', html)
        self.assertEqual(html, (ROOT / "web/v2/index.html").read_bytes())
        for name, mime in (("v2-app.js", "application/javascript"), ("v2-app.css", "text/css")):
            with self.subTest(asset=name):
                self.assertIn(('/v2/' + name).encode(), html)
                st, h, asset = self.request("GET", "/v2/" + name, cookie=c)
                self.assertEqual((st, h.get_content_type()), (200, mime))
                self.assertEqual(h["Cache-Control"], "no-store")
                self.assertEqual(h["X-Content-Type-Options"], "nosniff")
                self.assertEqual(asset, (ROOT / "web" / "v2" / name).read_bytes())
        st, h, licenses = self.request("GET", "/v2/THIRD-PARTY.txt", cookie=c)
        self.assertEqual((st, h.get_content_type()), (200, "text/plain"))
        self.assertIn(b"Permission is hereby granted", licenses)
        st, _, old = self.request("GET", "/", cookie=c)
        self.assertEqual(st, 200)
        self.assertEqual(old, (ROOT / "web/index.html").read_bytes())
        self.assertNotEqual(old, html)

    def test_scoped_routes_and_fixed_login_destination(self):
        c = self.login()
        self.assertEqual(self.request("GET", "/v2/missing.js", cookie=c)[0], 404)
        st, h, _ = self.request("POST", "/v2/", cookie=c)
        self.assertEqual((st, h["Allow"]), (405, "GET"))
        st, _, login = self.request("GET", "/login?next=v2")
        self.assertEqual(st, 200)
        self.assertIn(b"location.replace(next==='v2'?'/v2/':'/')", login)


if __name__ == "__main__":
    unittest.main()
