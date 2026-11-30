"""A loopback-only lineage explorer. Read project code, never execute SQL."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlparse

from .api import SelectJoinError
from .project import Project


def create_server(root, *, port=8765, as_of=None, full_refresh=False):
    root = Path(root).resolve()
    # The project import namespace is process-global; serialize reloads.
    lock = Lock()
    cached = None
    signature = None

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            nonlocal cached, signature
            # Only answer requests addressed to this machine. A page on another site that
            # points its hostname at 127.0.0.1 would otherwise be able to read the project.
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                self._send(403, b'{"error":"Forbidden"}', "application/json")
                return
            url = urlparse(self.path)
            params = parse_qs(url.query)
            if url.path == "/":
                body = Path(__file__).with_name("viewer.html").read_bytes()
                self._send(200, body, "text/html; charset=utf-8")
                return
            if url.path == "/logo.svg":
                body = Path(__file__).with_name("logo.svg").read_bytes()
                self._send(200, body, "image/svg+xml")
                return
            try:
                with lock:
                    from .development import fingerprint

                    current = fingerprint(root)
                    if cached is None or current != signature or url.path == "/api/project":
                        cached = Project.load(root, as_of=as_of, full_refresh=full_refresh)
                        signature = current
                    project = cached
                    if url.path == "/api/project":
                        result = project.lineage(include_columns=False)
                    elif url.path == "/api/model":
                        result = project.inspect(
                            params.get("name", [""])[0], include_expanded=False
                        )
                    elif url.path == "/api/sql":
                        result = {"sql": project.compile(params.get("name", [""])[0])}
                    elif url.path == "/api/lineage":
                        if not params.get("name", [""])[0]:
                            raise SelectJoinError("Select a model to focus lineage.")
                        result = project.lineage(
                            params.get("name", [None])[0],
                            params.get("column", [None])[0],
                            depth=int(params.get("depth", [1])[0]),
                            direction=params.get("direction", ["both"])[0],
                            limit=int(params.get("limit", [50])[0]),
                            include_columns=bool(params.get("column")),
                        )
                    else:
                        self._send(404, b'{"error":"Not found"}', "application/json")
                        return
                self._send(200, json.dumps(result).encode(), "application/json")
            except Exception as error:
                self._send(400, json.dumps({"error": str(error)}).encode(), "application/json")

        def _send(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise SelectJoinError("port must be between 0 and 65535.")
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(root, *, port=8765, as_of=None, full_refresh=False):
    with create_server(root, port=port, as_of=as_of, full_refresh=full_refresh) as server:
        print(f"Lineage explorer: http://127.0.0.1:{server.server_port}", flush=True)
        print("Press Ctrl+C to stop. No SQL is executed.", flush=True)
        server.serve_forever()
