from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8088"))
ORCHESTRATOR_BASE = os.environ.get("ORCHESTRATOR_BASE", "http://127.0.0.1:8090").rstrip("/")
ROOT = Path(__file__).resolve().parent.parent
HTML_PATH = ROOT / "services" / "frontend" / "new2.html"
API_PATHS = {"/status", "/incidents", "/simulate", "/predict"}


def _load_html() -> bytes:
    html = HTML_PATH.read_text(encoding="utf-8", errors="replace")
    injected = (
        "<script>"
        "window.ARC_API_BASE = window.location.origin;"
        "localStorage.setItem('arc_api_base', window.location.origin);"
        "</script>"
    )
    if "</head>" in html:
        html = html.replace("</head>", injected + "\n</head>", 1)
    else:
        html = injected + html
    return html.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "ARCNew2Local/1.0"

    def _send(self, code: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _proxy(self) -> None:
        target = ORCHESTRATOR_BASE + self.path
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(content_length) if content_length else None
        headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
        req = Request(target, data=body, headers=headers, method=self.command)
        try:
            with urlopen(req, timeout=20) as resp:
                data = resp.read()
                content_type = resp.headers.get("Content-Type", "application/json; charset=utf-8")
                self._send(resp.status, data, content_type)
        except HTTPError as exc:
            data = exc.read() if exc.fp else str(exc).encode("utf-8")
            content_type = exc.headers.get("Content-Type", "application/json; charset=utf-8")
            self._send(exc.code, data, content_type)
        except URLError as exc:
            payload = json.dumps({"error": f"orchestrator unreachable: {exc.reason}"}).encode("utf-8")
            self._send(503, payload, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html", "/new2.html"):
            self._send(200, _load_html(), "text/html; charset=utf-8")
            return
        if self.path == "/health":
            payload = json.dumps(
                {"status": "healthy", "service": "new2-local-host", "orchestrator_base": ORCHESTRATOR_BASE}
            ).encode("utf-8")
            self._send(200, payload, "application/json; charset=utf-8")
            return
        if self.path.startswith(tuple(API_PATHS)):
            self._proxy()
            return
        self._send(404, b"not found")

    def do_POST(self) -> None:  # noqa: N802
        if self.path in API_PATHS:
            self._proxy()
            return
        self._send(404, b"not found")

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stdout.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))
        sys.stdout.flush()


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Serving {HTML_PATH} at http://{HOST}:{PORT} -> {ORCHESTRATOR_BASE}", flush=True)
    server.serve_forever()
