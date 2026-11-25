"""The only module of the package that opens a connection (standard library `urllib`, no SDK, no new dependency).

Rules, all enforced here and tested against a local fake server (tests/fake_llm_server.py): HTTPS with certificate and host name verification
(there is no switch to turn it off), plain http only for a loopback host, no redirect is followed (a redirect would carry the key to another host),
a timeout on every request, a bounded response size, a truncated body is an error, and the client identifies itself only as `legacy-graph`
(the only headers sent are the ones the caller passes plus `User-Agent`; the library adds `Host` and `Content-Length`).

Nothing is sent unless a provider (providers.py) calls `Transport.request`, and a provider is built only after the live gate has passed.
"""
from __future__ import annotations

import http.client
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from .urlcheck import check_base_url, is_loopback_host

USER_AGENT = "legacy-graph"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class TransportError(RuntimeError):
    """The request did not produce a complete HTTP response (timeout, connection failure, truncated or oversize body, refused URL)."""

    def __init__(self, message: str, *, retryable: bool = False, fatal: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.fatal = fatal                   # the run must stop: every later request would fail the same way (TLS failure, refused URL)


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]          # lower-case names
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def tls_context() -> ssl.SSLContext:
    """The context every https request uses: certificate and host name verification on (the library default; there is no way to relax it here)."""
    return ssl.create_default_context()


def _opener(loopback: bool) -> urllib.request.OpenerDirector:
    handlers = [_NoRedirect(), urllib.request.HTTPSHandler(context=tls_context())]
    if loopback:
        handlers.append(urllib.request.ProxyHandler({}))      # a local server is never reached through a proxy
    return urllib.request.build_opener(*handlers)


class Transport:
    def __init__(self, timeout: float = 60.0, max_bytes: int = MAX_RESPONSE_BYTES):
        self.timeout, self.max_bytes = timeout, max_bytes

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> Response:
        parts = urlsplit(url)
        try:
            check_base_url(f"{parts.scheme}://{parts.netloc}")
        except ValueError as e:
            raise TransportError(f"refused URL: {e}", fatal=True) from None
        hdrs = {**headers, "User-Agent": USER_AGENT}
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        opener = _opener(is_loopback_host(parts.hostname or ""))
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return self._read(resp, resp.status)
        except urllib.error.HTTPError as e:
            try:
                return self._read(e, e.code)
            finally:
                e.close()
        except (TimeoutError, socket.timeout):
            raise TransportError(f"timed out after {self.timeout:g} s", retryable=True) from None
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise TransportError(f"timed out after {self.timeout:g} s", retryable=True) from None
            if isinstance(reason, ssl.SSLError):
                raise TransportError(f"TLS error: {getattr(reason, 'reason', None) or 'certificate or handshake failure'}", fatal=True) from None
            raise TransportError(f"connection failed: {type(reason).__name__}", retryable=True) from None
        except (http.client.HTTPException, ConnectionError, OSError) as e:
            raise TransportError(f"connection failed: {type(e).__name__}", retryable=True) from None

    def _read(self, resp, status: int) -> Response:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        declared = headers.get("content-length")
        chunks, total = [], 0
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_bytes:
                    raise TransportError(f"response larger than {self.max_bytes} bytes")
                chunks.append(chunk)
        except http.client.IncompleteRead:
            raise TransportError("response body truncated", retryable=True) from None
        except (TimeoutError, socket.timeout):
            raise TransportError(f"timed out after {self.timeout:g} s while reading the response", retryable=True) from None
        except (http.client.HTTPException, ConnectionError, OSError) as e:
            raise TransportError(f"connection failed while reading the response: {type(e).__name__}", retryable=True) from None
        if declared is not None and declared.isdigit() and total < int(declared):
            raise TransportError("response body truncated", retryable=True)
        return Response(status, headers, b"".join(chunks))
