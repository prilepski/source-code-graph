"""The local HTTP server of the viewer (standard library only).

Threat model: the repository that was read is untrusted, and so is any web page open in the same browser. The server therefore
* binds to 127.0.0.1 unless told otherwise (and `--host` prints a warning), answers GET and HEAD only, writes nothing and serves no database file;
* refuses a request whose `Host` header is not the address it is bound to (DNS rebinding) and one whose `Origin` is somebody else's; sends no CORS headers;
* serves static files only from `<output.dir>/viewer/` after decoding the path and checking the resolved file lies inside it (no `..`, no backslash, no NUL, no colon (NTFS streams), no
  trailing dot or space, no dot files, no directory listings, only known file types);
* sends a strict Content-Security-Policy (scripts, styles and fetches from itself only; no inline script), `nosniff`, `no-referrer` and `no-store` on API answers;
* limits the request line, the number of parameters and values, concurrent requests and idle time on a connection.
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from .api import ViewerApp

MAX_REQUEST_TARGET = 4096
MAX_CONCURRENT = 16
IDLE_TIMEOUT_SECONDS = 15
MAX_STATIC_BYTES = 16 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8",
        ".png": "image/png", ".ico": "image/x-icon"}


def unsafe_segment(part: str) -> bool:
    """A path segment that is never served: empty, `.`, `..`, a dot file, or one that Windows would read as something else.

    `:` is the NTFS alternate data stream marker (`name::$DATA` is the file itself, `name:stream` another stream) and a trailing dot or
    space is dropped by Windows (`index.html.` is `index.html`). No file of the bundle has either, so they are refused on every platform.
    """
    return part in ("", ".", "..") or part.startswith(".") or ":" in part or part.endswith((".", " "))


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def allowed_hosts(host: str, port: int) -> set[str]:
    """The `Host` header values accepted: the bound address, and `localhost` for a loopback bind (a wildcard bind also accepts IP literals: see `host_ok`)."""
    names = {host} | ({"localhost"} if is_loopback(host) else set())
    return {(f"[{n}]" if ":" in n else n) + f":{port}" for n in names}


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"          # on Windows SO_REUSEADDR would let another process share the port
    request_queue_size = 32

    def __init__(self, app: ViewerApp, host: str = "127.0.0.1", port: int = 8765, verbose: bool = False):
        self.app = app
        self.verbose = verbose
        self.bind_host = host
        self.slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), Handler)
        self.port = self.server_address[1]
        self.hosts = allowed_hosts(host, self.port)
        self.wildcard = host in ("0.0.0.0", "::", "")

    def host_ok(self, value: str | None) -> bool:
        if not value:
            return False
        v = value.strip().lower()
        if v in self.hosts:
            return True
        if self.wildcard and v.endswith(f":{self.port}"):
            return _is_ip_literal(v.rsplit(":", 1)[0])             # an IP literal cannot be a DNS-rebinding name
        return False

    def origin_ok(self, value: str | None) -> bool:
        if value is None:
            return True
        v = value.strip().lower()
        return v.startswith("http://") and self.host_ok(v[len("http://"):])

    @property
    def url(self) -> str:
        h = self.bind_host if self.bind_host not in ("0.0.0.0", "::", "") else "127.0.0.1"
        return f"http://{'[' + h + ']' if ':' in h else h}:{self.port}/"


class Handler(BaseHTTPRequestHandler):
    server_version = "legacy-graph-viewer"
    sys_version = ""
    protocol_version = "HTTP/1.0"                   # one request per connection: no keep-alive state to get wrong
    timeout = IDLE_TIMEOUT_SECONDS
    server: ViewerServer

    # ---- plumbing
    def log_message(self, fmt, *args):             # one short line per request on stderr, only with --verbose; never the query string
        if self.server.verbose:
            print(f"{self.address_string()} {self.command} {self.path.split('?', 1)[0]} {args[1] if len(args) > 1 else ''}", file=sys.stderr)

    def end_headers(self):                           # every response, including the ones http.server writes itself
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        super().end_headers()

    def _send(self, status: int, body: bytes, content_type: str, *, cache: str = "no-store", head: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Connection", "close")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _json(self, status: int, obj: dict, head: bool = False):
        text = json.dumps(obj, ensure_ascii=True, separators=(",", ":"))
        body = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").encode("ascii")    # data is never markup, even if something sniffs it as HTML
        if len(body) > MAX_JSON_BYTES:
            body = json.dumps({"status": "error", "message": "the answer is too large; narrow the request"}).encode("ascii")
            status = 413
        self._send(status, body, "application/json; charset=utf-8", head=head)

    def send_error(self, code, message=None, explain=None):          # short plain-text errors instead of http.server's HTML page
        text = (message or "error") if isinstance(message, str) else "error"
        try:
            self._send(code, (f"{code} {text}\n").encode("utf-8", "replace"), "text/plain; charset=utf-8")
        except OSError:
            pass

    def _method_not_allowed(self):
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _method_not_allowed

    def do_HEAD(self):
        self._serve(head=True)

    def do_GET(self):
        self._serve(head=False)

    # ---- one request
    def _serve(self, head: bool):
        target = self.path
        if len(target) > MAX_REQUEST_TARGET:
            return self.send_error(414, "request target too long")
        if not target.startswith("/") or target.startswith("//"):
            return self.send_error(400, "bad request target")
        if not self.server.host_ok(self.headers.get("Host")):
            return self.send_error(403, "this Host is not served (the viewer answers only on its own address)")
        if not self.server.origin_ok(self.headers.get("Origin")):
            return self.send_error(403, "cross-origin requests are not served")
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.send_error(403, "cross-site requests are not served")
        if self.headers.get("Content-Length") not in (None, "0") or self.headers.get("Transfer-Encoding"):
            return self.send_error(400, "a request body is not accepted")
        path, _, query = target.partition("?")
        if not self.server.slots.acquire(blocking=False):
            return self.send_error(503, "busy; retry")
        try:
            if path == "/api" or path.startswith("/api/"):
                self._api(path[len("/api/"):] if path != "/api" else "", query, head)
            else:
                self._static(path, head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:                                              # never leak a traceback or a path to the client
            print("viewer: internal error\n" + traceback.format_exc(), file=sys.stderr)
            try:
                self._json(500, {"status": "error", "message": "internal error; see the server's stderr"}, head)
            except OSError:
                pass
        finally:
            self.server.slots.release()

    def _api(self, name: str, query: str, head: bool):
        name = unquote(name)
        if "/" in name or not name.replace("_", "").isalnum():
            return self._json(404, {"status": "error", "message": "no such endpoint"}, head)
        status, body = self.server.app.handle(name, query)
        self._json(status, body, head)

    def _static(self, raw_path: str, head: bool):
        path = unquote(raw_path)
        if "\x00" in path or "\\" in path:
            return self.send_error(404, "not found")
        parts = path.split("/")[1:]
        if path.endswith("/") and path != "/":
            return self.send_error(404, "not found")                    # no directory listings
        if parts == [""]:
            parts = ["index.html"]
        if any(unsafe_segment(p) for p in parts):
            return self.send_error(404, "not found")
        root = self.server.app.viewer_root
        try:
            target = root.joinpath(*parts).resolve()
            target.relative_to(root)
        except (ValueError, OSError):
            return self.send_error(404, "not found")
        ctype = MIME.get(target.suffix.lower())
        if ctype is None or not target.is_file():
            return self.send_error(404, "not found")
        try:
            if target.stat().st_size > MAX_STATIC_BYTES:
                return self.send_error(404, "not found")
            data = target.read_bytes()
        except OSError:
            return self.send_error(404, "not found")
        self._send(200, data, ctype, cache="no-cache", head=head)


def make_server(out_dir: Path | str, host: str = "127.0.0.1", port: int = 8765, *, immutable: bool = False, verbose: bool = False) -> ViewerServer:
    """Open the graph (raises `DatabaseError` for a missing, foreign or incompatible database) and bind the server. `port=0` picks a free port."""
    app = ViewerApp(out_dir, immutable=immutable)
    return ViewerServer(app, host, port, verbose=verbose)
