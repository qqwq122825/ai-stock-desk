"""Serve the built Vue preview and a narrow, paper-only GET API on loopback."""
import argparse
import json
import re
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .repository import Repository, connection_factory

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
ASSET_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
               ".png": "image/png", ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, repository, dist=DIST, **kwargs):
        self.repository, self.dist = repository, Path(dist).resolve()
        super().__init__(*args, **kwargs)

    def log_request(self, code="-", size="-"):
        # Request targets can contain arbitrary and potentially sensitive input.
        self.log_message("%s %s", self.command, code)

    def send(self, status, data, kind="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; connect-src 'self'")
        if status == 405:
            self.send_header("Allow", "GET")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        port = self.server.server_port
        allowed = {"localhost", "127.0.0.1"} if port == 80 else set()
        allowed.update((f"localhost:{port}", f"127.0.0.1:{port}"))
        if self.headers.get("Host", "").lower() not in allowed:
            return self.send(400, {"error": "仅接受本机请求"})
        try:
            url = urlsplit(self.path)
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=2)
        except ValueError:
            return self.send(400, {"error": "请求无效"})
        path = url.path
        if url.netloc or url.scheme or url.fragment:
            return self.send(400, {"error": "请求无效"})
        if path.startswith("/api/"):
            if params and params != {"account": ["paper"]}:
                return self.send(400, {"error": "仅提供模拟盘只读数据"})
            try:
                if path == "/api/v1/health":
                    payload = self.repository.health()
                elif path == "/api/v1/candidates":
                    payload = self.repository.candidates()
                elif (m := re.fullmatch(r"/api/v1/reviews/([1-9][0-9]{0,17})", path)):
                    payload = self.repository.review(int(m[1]))
                else:
                    payload = None
            except Exception as exc:
                self.log_message("preview read failed (%s)", type(exc).__name__)
                return self.send(503, {"error": "预览数据库暂不可用，请检查独立实例及只读配置"})
            return (self.send(200, payload) if payload is not None else
                    self.send(404, {"error": "未找到记录或接口"}))
        if path in ("/", "/index.html"):
            filename, kind = self.dist / "index.html", "text/html; charset=utf-8"
        elif re.fullmatch(r"/assets/[A-Za-z0-9_-]+\.[A-Za-z0-9]+", path):
            filename = self.dist / path.lstrip("/")
            kind = ASSET_TYPES.get(filename.suffix)
        else:
            return self.send(404, {"error": "未找到静态文件"})
        if not kind or not filename.resolve().is_relative_to(self.dist):
            return self.send(404, {"error": "未找到静态文件"})
        try:
            data = filename.read_bytes()
        except OSError:
            return self.send(404, {"error": "静态文件不存在，请先构建 Vue 预览"})
        return self.send(200, data, kind)

    def read_only(self):
        return self.send(405, {"error": "预览版只读，不支持此操作"})

    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = read_only


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be in range 1..65535")
    try:
        repo = Repository(connection_factory())
    except (ImportError, ValueError) as exc:
        parser.exit(2, f"预览配置未就绪：{exc}\n")
    if not (DIST / "index.html").is_file():
        parser.exit(2, "尚未构建 preview/frontend/dist/index.html\n")
    with ThreadingHTTPServer(("127.0.0.1", args.port), partial(Handler, repository=repo)) as server:
        print(f"Vue + MySQL 只读预览 http://127.0.0.1:{args.port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
