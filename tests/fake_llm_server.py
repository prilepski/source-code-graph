"""A fake model API on 127.0.0.1 (port 0), for the provider tests: the only server any test of the LLM layer talks to. No real network is involved.

It speaks the two wire protocols the providers use (anthropic: POST /v1/messages, GET /v1/models; openai: POST /chat/completions, GET /models; and the
GitHub-style catalog GET /catalog/models), records every request (method, path, headers, body) and every connection, and misbehaves on demand
(`Reply`: any status, headers, a body cut short, a delay).

    with FakeLlm("anthropic") as srv:
        srv.chat_replies.append(Reply(429, {"error": {"message": "slow down"}}, {"Retry-After": "2"}))
        ...                                       # then the default behaviour answers every request validly
        assert srv.connections == 0
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class Reply:
    status: int = 200
    body: object = None                 # dict / list -> JSON; str / bytes -> as is
    headers: dict = field(default_factory=dict)
    truncate: bool = False              # declare the full Content-Length, send half, close
    delay: float = 0.0
    raw_length: int | None = None       # override Content-Length


@dataclass
class Seen:
    method: str
    path: str
    headers: dict
    body: bytes

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def wrap(wire: str, text: str, out_tokens: int | None = 20) -> dict:
    if wire == "anthropic":
        d = {"id": "msg_1", "type": "message", "role": "assistant", "content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
        if out_tokens is not None:
            d["usage"] = {"input_tokens": 100, "output_tokens": out_tokens}
        return d
    d = {"id": "c1", "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
    if out_tokens is not None:
        d["usage"] = {"prompt_tokens": 100, "completion_tokens": out_tokens, "total_tokens": 100 + out_tokens}
    return d


def user_content(seen: Seen) -> dict:
    """The stage-1 (or selection) request the client sent: the one user message, parsed."""
    msgs = seen.json()["messages"]
    assert len(msgs) == 1 and msgs[0]["role"] == "user"
    return json.loads(msgs[0]["content"])


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.connections = 0

    def get_request(self):
        r = super().get_request()
        self.connections += 1
        return r


class FakeLlm:
    def __init__(self, wire: str = "anthropic", out_tokens: int | None = 20):
        self.wire, self.out_tokens = wire, out_tokens
        self.chat_replies: deque[Reply] = deque()        # consumed first, one per chat request
        self.models_reply: Reply | None = None            # reply for the model listing routes; None: 404
        self.select_model: str | None = None              # what the selector answers (None: the first catalog id)
        self.select_reason = "fits the task"
        self.seen: list[Seen] = []
        self.lock = threading.Lock()
        self.chat_count = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _serve(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                seen = Seen(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
                with outer.lock:
                    outer.seen.append(seen)
                reply = outer.respond(seen)
                if reply.delay:
                    time.sleep(reply.delay)
                data = reply.body if isinstance(reply.body, (bytes, bytearray)) else (reply.body.encode("utf-8") if isinstance(reply.body, str)
                                                                                    else json.dumps(reply.body).encode("utf-8"))
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(reply.raw_length if reply.raw_length is not None else len(data)))
                for k, v in reply.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(data[: len(data) // 2] if reply.truncate else data)
                    self.wfile.flush()
                except OSError:
                    pass
                if reply.truncate:
                    self.close_connection = True

            do_GET = do_POST = _serve

        self.httpd = _Server(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=lambda: self.httpd.serve_forever(poll_interval=0.02), daemon=True)

    # ---- behaviour
    def respond(self, seen: Seen) -> Reply:
        path = seen.path.split("?")[0]
        if seen.method == "GET":
            if path in ("/v1/models", "/models", "/catalog/models"):
                return self.models_reply or Reply(404, {"error": {"message": "no such route"}})
            return Reply(404, {"error": {"message": "no such route"}})
        if path not in ("/v1/messages", "/chat/completions"):
            return Reply(404, {"error": {"message": "no such route"}})
        with self.lock:
            self.chat_count += 1
            if self.chat_replies:
                return self.chat_replies.popleft()
        return Reply(200, wrap(self.wire, self.default_answer(seen), self.out_tokens))

    def default_answer(self, seen: Seen) -> str:
        req = user_content(seen)
        if req.get("schema") == "legacy-graph.llm-model-selection/1":
            return json.dumps({"model": self.select_model or req["choices"][0], "reason": self.select_reason})
        cands = req["candidates"]
        if cands:
            return json.dumps({"choice": cands[0]["id"], "confidence": 0.95, "evidence": f"{req['reference']['text']} ~ {cands[0]['name']}",
                               "reason": "same name"})
        return json.dumps({"choice": "none", "confidence": 0.7, "evidence": "", "reason": "no candidate"})

    # ---- plumbing
    @property
    def connections(self) -> int:
        return self.httpd.connections

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def chats(self) -> list[Seen]:
        return [s for s in self.seen if s.method == "POST"]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
