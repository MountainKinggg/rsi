"""Local HTTP gateway between a sandboxed harness and the executor model.

The harness process has no network access except this port and never sees the
API key. The gateway (1) forces the executor model, (2) enforces a per-task
call and token budget, (3) records usage and the full trajectory per task.
"""

import json


import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import llm

ALLOWED = {
    "messages",
    "tools",
    "tool_choice",
    "temperature",
    "top_p",
    "max_tokens",
    "response_format",
    "seed",
    "stop",
    "reasoning",
}


def public_message(msg):
    """Persist observable actions only. Do not log provider reasoning fields."""
    public = {
        k: v
        for k, v in msg.items()
        if k in ("role", "content", "name", "tool_calls", "tool_call_id") and v is not None
    }
    if public.get("role") == "assistant":
        public["content"] = public.get("content") or ""
    return public


class ReplayError(ValueError):
    """A shared prefix failed validation. Stop without losing completed tasks."""


class LocalServer(ThreadingHTTPServer):
    # Many short replay calls may arrive while the OS still queues new workers.
    request_queue_size = 64


class Gateway:
    def __init__(self):
        self.tasks = {}  # token -> state
        self.lock = threading.Lock()
        gw = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(n))
                    code, out = gw.handle(self.headers.get("X-Task-Token", ""), body)
                except Exception as e:
                    code, out = 500, {"error": f"{type(e).__name__}: {e}"}
                data = json.dumps(out).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the task process was killed (time limit) while its call was in flight

        self.server = LocalServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def register(self, tag, limits, traj_path):
        token = secrets.token_hex(16)
        self.tasks[token] = {
            "tag": tag,
            "limits": limits,
            "traj": traj_path,
            "prefix": [],
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost": 0.0,
            "llm_seconds": 0.0,
            "errors": 0,
        }
        return token

    def finish(self, token):
        with self.lock:
            st = self.tasks.pop(token)
        if st.get("fatal"):
            raise st["fatal"]
        return {
            k: (round(v, 6) if isinstance(v, float) else v)
            for k, v in st.items()
            if k in ("calls", "prompt_tokens", "completion_tokens", "cost", "llm_seconds", "errors")
        }

    def handle(self, token, body):
        st = self.tasks.get(token)
        if st is None:
            return 403, {"error": "unknown task token"}
        lim = st["limits"]
        with self.lock:
            if st.get("fatal"):
                return 429, {"error": "project_stopped", "detail": str(st["fatal"])}
            used = st["prompt_tokens"] + st["completion_tokens"]
            if st["calls"] >= lim["max_calls"] or used >= lim["max_tokens"]:
                return 429, {
                    "error": "budget_exceeded",
                    "detail": f"calls {st['calls']}/{lim['max_calls']}, tokens {used}/{lim['max_tokens']}",
                }
            st["calls"] += 1
        payload = {k: v for k, v in body.items() if k in ALLOWED}
        payload["max_tokens"] = min(int(payload.get("max_tokens") or 8000), lim["max_output"])
        try:
            msg, usage = llm.chat("executor", payload, tag=st["tag"])
        except (llm.BudgetExceeded, llm.ConfigurationError) as e:
            with self.lock:
                st["fatal"] = e
            return 429, {"error": "project_stopped", "detail": str(e)}
        except llm.LLMError as e:
            with self.lock:
                st["errors"] += 1
            return 502, {"error": "llm_error", "detail": str(e)[:500]}
        with self.lock:
            st["prompt_tokens"] += usage["prompt_tokens"]
            st["completion_tokens"] += usage["completion_tokens"]
            st["cost"] += usage["cost"]
            st["llm_seconds"] += usage["seconds"]
            msgs = [public_message(m) for m in payload.get("messages", [])]
            prefix = st["prefix"]
            reset = msgs[: len(prefix)] != prefix
            new = msgs if reset else msgs[len(prefix) :]
            answer = public_message(msg)
            st["prefix"] = msgs + [answer]
            with open(st["traj"], "a") as f:
                f.write(
                    json.dumps(
                        {"reset": reset, "new_messages": new, "response": answer, "usage": usage}
                    )
                    + "\n"
                )
        return 200, {"message": msg, "usage": usage}
