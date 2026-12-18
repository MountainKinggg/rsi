"""Human-written baseline: a plain tool loop with one SQL tool and a submit tool."""
import json
import sqlite3
import time

SYSTEM = """You are a careful data analyst. Answer the question by writing one SQLite query.
Use run_sql to look at the schema and the data and to test your query. When you are confident, call submit with the final query.
Return only the columns the question asks for."""

TOOLS = [
    {"type": "function", "function": {
        "name": "run_sql", "description": "Run a read-only SQLite query and see the first rows.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "submit", "description": "Submit the final SQL query. Ends the task.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
]


def run_sql(db_path, query, max_rows=20, seconds=20):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    deadline = time.time() + seconds
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    try:
        cur = con.execute(query)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max_rows + 1)
        text = " | ".join(cols) + "\n" + "\n".join(" | ".join(str(v)[:80] for v in r) for r in rows[:max_rows])
        if len(rows) > max_rows:
            text += f"\n... (more rows not shown)"
        return True, text
    except Exception as e:
        return False, f"ERROR: {e}"
    finally:
        con.close()


def solve(task, llm):
    db = task["db_path"]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    schema = "\n\n".join(r[0] for r in con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"))
    con.close()
    user = f"Database schema:\n{schema}\n\nQuestion: {task['question']}"
    if task["evidence"]:
        user += f"\nHint: {task['evidence']}"
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    last_good = ""
    for _ in range(10):
        try:
            msg = llm.chat(messages, tools=TOOLS)
        except Exception:
            break
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls or None})
        if not calls:
            messages.append({"role": "user", "content": "Use run_sql to test, or call submit with the final SQL."})
            continue
        for c in calls:
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            if c["function"]["name"] == "submit" and args.get("sql"):
                return {"sql": args["sql"]}
            ok, out = run_sql(db, args.get("query", ""))
            if ok:
                last_good = args["query"]
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
    return {"sql": last_good}
