"""The only place that talks to the model API.

Every call is appended to runs/ledger.jsonl with a role (executor / improver),
so experiment cost and final-harness cost can be reported separately.
"""

import fcntl
import json
import uuid
from contextlib import contextmanager
import os
import threading
import time
import urllib.error
import urllib.request

from .paths import CONFIG, ENV, LEDGER

_lock = threading.Lock()
_cfg = None


class LLMError(Exception):
    pass


class ConfigurationError(LLMError):
    """Evaluation cannot start without functioning provider credentials."""


class BudgetExceeded(LLMError):
    pass


def config():
    """Load config.json and the key from .env once. Built fully before it is published,
    because many worker threads call this at the same time."""
    global _cfg
    if _cfg is None:
        with _lock:
            if _cfg is None:
                cfg = json.loads(CONFIG.read_text())
                settings = {}
                for line in ENV.read_text().splitlines() if ENV.exists() else []:
                    k, sep, v = line.partition("=")
                    if sep and k.strip() in ("RSI_API_KEY", "RSI_BASE_URL"):
                        settings[k.strip()] = v.strip()
                cfg["api_key"] = os.environ.get("RSI_API_KEY", settings.get("RSI_API_KEY"))
                if not cfg["api_key"] or "your-key-here" in cfg["api_key"]:
                    raise ConfigurationError(
                        "Provide RSI_API_KEY for live inference. Use ./rsi replay for recorded results."
                    )
                cfg["base_url"] = os.environ.get(
                    "RSI_BASE_URL", settings.get("RSI_BASE_URL", cfg["base_url"])
                ).rstrip("/")
                _cfg = cfg
    return _cfg


def spent_usd():
    """Total dollars in the ledger (all roles)."""
    if not LEDGER.exists():
        return 0.0
    with LEDGER.open() as stream:
        return sum(json.loads(l).get("cost", 0) or 0 for l in stream if l.endswith("\n"))


_cursor = 0
_total = 0.0


def _recorded_cost():
    """Account for calls made by other local benchmark processes too."""
    global _cursor, _total
    if not LEDGER.exists() or LEDGER.stat().st_size < _cursor:
        _cursor = 0
        _total = 0.0
    if LEDGER.exists():
        with LEDGER.open("rb") as log:
            log.seek(_cursor)
            for line in log:
                if not line.endswith(b"\n"):
                    break
                _total += json.loads(line).get("cost") or 0
                _cursor = log.tell()
    return _total


@contextmanager
def _reservations():
    LEDGER.parent.mkdir(exist_ok=True, parents=True)
    with _lock, (LEDGER.parent / ".reservations").open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        holds = json.loads(f.read() or "{}")
        for key, (pid, amount) in list(holds.items()):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                del holds[key]
        yield holds
        f.seek(0)
        f.truncate()
        f.write(json.dumps(holds))
        f.flush()


def chat(role, payload, tag="", timeout=240, retries=5):
    """Reserve estimated upper-bound cost before each request, then use provider charges."""
    cfg = config()
    cap = min(float(cfg["budget_usd"]), float(os.getenv("RSI_SPEND_LIMIT", "inf")))
    size = len(json.dumps(payload, ensure_ascii=False).encode())
    # Conservative estimates based on the recorded routing. Provider billing is authoritative.
    rate_in, rate_out = (0.16, 1.45) if role == "executor" else (1.2, 4.0)
    reserve = (rate_in * (size + 1000) + rate_out * (payload.get("max_tokens") or 8000)) / 1e6
    rid = uuid.uuid4().hex
    with _reservations() as holds:
        if _recorded_cost() + sum(r[1] for r in holds.values()) + reserve > cap:
            raise BudgetExceeded(f"project spend limit ${cap:.2f} would be at risk")
        holds[rid] = (os.getpid(), reserve)
    try:
        return _request(role, payload, tag, timeout, retries)
    finally:
        with _reservations() as holds:
            holds.pop(rid, None)


def _request(role, payload, tag, timeout, retries):
    """POST one chat completion for `role` ('executor' or 'improver').

    The model and provider routing come from config.json, never from the caller.
    Returns (message, usage). Retries timeouts, 429 and 5xx with backoff.
    """
    cfg = config()
    body = dict(payload)
    body["model"] = cfg[role]["model"]
    body["provider"] = cfg[role]["provider"]
    body["usage"] = {"include": True}
    data = json.dumps(body).encode()
    last = None
    for attempt in range(retries):
        t0 = time.time()
        try:
            req = urllib.request.Request(
                cfg["base_url"] + "/chat/completions",
                data=data,
                headers={
                    "Authorization": "Bearer " + cfg["api_key"],
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
            if out.get("error") or not out.get("choices"):
                raise LLMError("bad response: " + json.dumps(out)[:400])
            choice = out["choices"][0]
            if choice.get("error"):
                raise LLMError("provider error: " + json.dumps(choice["error"])[:400])
            msg, usage = choice["message"], out.get("usage") or {}
            _log(role, tag, out, usage, time.time() - t0, "ok")
            usage = {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
                "cost": usage.get("cost", 0) or 0,
                "seconds": round(time.time() - t0, 2),
                "finish_reason": choice.get("finish_reason"),
            }
            return msg, usage
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")[:400]
            last = f"HTTP {e.code}: {text}"
            if e.code not in (408, 429, 500, 502, 503, 504, 520, 522, 524, 529):
                _log(role, tag, {}, {}, time.time() - t0, last)
                if e.code in (401, 402, 403):
                    raise ConfigurationError(f"Provider rejected live inference (HTTP {e.code})")
                raise LLMError(last)
        except LLMError as e:
            last = str(e)
        except Exception as e:  # timeouts, connection resets, bad JSON
            last = f"{type(e).__name__}: {e}"
        _log(role, tag, {}, {}, time.time() - t0, "retry: " + str(last)[:200])
        time.sleep(min(30, 2**attempt))
    raise LLMError(f"gave up after {retries} attempts: {last}")


def _log(role, tag, out, usage, seconds, status):
    row = {
        "ts": round(time.time(), 1),
        "role": role,
        "tag": tag,
        "model": out.get("model"),
        "provider": out.get("provider"),
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "cost": usage.get("cost", 0) or 0,
        "seconds": round(seconds, 2),
        "status": status,
    }
    with _reservations():
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with LEDGER.open("a") as f:
            f.write(json.dumps(row) + "\n")
