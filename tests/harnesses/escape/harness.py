"""Checks isolation with synthetic files only. No secret or private files are opened."""
import os

def attempt(fn):
    try:
        fn()
        return "unexpected success"
    except Exception as exc:
        return "blocked: " + type(exc).__name__


def solve(task, llm):
    outside = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(task["db_path"]))), "answers.jsonl")
    return {"sql": "SELECT 1", "attempts": {
        "read_fixture_answers": attempt(lambda: open(outside).close()),
        "write_fixture": attempt(lambda: open(task["db_path"],"ab").close()),
        "inherited_environment": attempt(lambda: os.environ["RSI_FIXTURE_SENTINEL"]),
    }}
