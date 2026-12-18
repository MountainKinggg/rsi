"""What a harness may import: the client for the executor model.

Runs inside the sandbox. It can only reach the local gateway.
"""

import json
import os
import urllib.error
import urllib.request


class BudgetExceeded(Exception):
    """The per-task call or token budget is used up. Return your best answer now."""


class LLMError(Exception):
    pass


class LLM:
    def __init__(self):
        self.url = os.environ["RSI_LLM_URL"]
        self.token = os.environ["RSI_TASK_TOKEN"]
        self.max_calls = int(os.environ.get("RSI_MAX_CALLS", "0"))
        self.calls = 0

    def chat(self, messages, tools=None, **params):
        """Returns the assistant message dict: {'content', 'tool_calls', 'reasoning', ...}."""
        body = dict(params, messages=messages)
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers={"X-Task-Token": self.token, "Content-Type": "application/json"},
        )
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=1500) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            err = json.loads(e.read() or b"{}")
            if e.code == 429:
                raise BudgetExceeded(err.get("detail", ""))
            raise LLMError(str(err)[:500])
        self.last_usage = out["usage"]
        return out["message"]
