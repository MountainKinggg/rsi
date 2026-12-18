"""Calls the model; the test replaces the model with one that returns junk or fails."""
import hlib


def solve(task, llm):
    seen = []
    for _ in range(6):
        try:
            msg = llm.chat([{"role": "user", "content": "hi"}])
            seen.append("content" if msg.get("content") else "empty")
        except hlib.BudgetExceeded:
            seen.append("budget")
            break
        except hlib.LLMError:
            seen.append("llm_error")
    return {"sql": "SELECT 1", "seen": seen}
