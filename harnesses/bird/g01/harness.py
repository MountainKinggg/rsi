"""Tool loop with a *verifying* submit tool.

submit runs the candidate SQL: errors, non-SELECTs and suspiciously empty
results are bounced back with a concrete message instead of being accepted.
When the step budget is used up, the executor is forced into one final
submit-only call so an answer query is always produced.
"""
import json
import re
import sqlite3
import time

MAX_STEPS = 12

SYSTEM = """You are a careful data analyst. Answer the question with ONE SQLite SELECT query.

Use run_sql to inspect tables and test ideas. Then call submit with the final query.

Rules for the final query:
- Return exactly the columns the question asks for (same order) and nothing else: no extra id, name or ordering columns.
- Never submit an exploration query (e.g. SELECT * FROM one table) as the answer: build the full query the question asks for.
- Follow the Hint/evidence exactly: it tells you which columns to use, what code values mean and which scale to use (fraction vs percent).
- If a table mixes aggregation levels (per-school and per-district rows, per-year and per-month rows), find the type column and filter to the level the question asks for.
- Check filters against the real data first (SELECT DISTINCT col FROM t) instead of guessing values.
- Round only where the question asks for it, and match the scale of the question (percent vs fraction).
- Test the final query with run_sql before calling submit."""

TOOLS = [
    {"type": "function", "function": {
        "name": "run_sql", "description": "Run a read-only SQLite query and see the first rows.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "submit", "description": "Submit the final SQL SELECT query. Ends the task.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
]
SUBMIT_ONLY = [TOOLS[1]]


def _is_select(q):
    return bool(re.match(r"(?is)\s*(with|select)\b", q or ""))


def execute(db_path, query, max_rows=20, seconds=25):
    """Run query read-only; return (ok, text, nrows, columns)."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    deadline = time.time() + seconds
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    try:
        cur = con.execute(query)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max_rows + 1)
        text = " | ".join(cols) + "\n" + "\n".join(
            " | ".join(str(v)[:80] for v in r) for r in rows[:max_rows])
        if len(rows) > max_rows:
            text += "\n... (more rows not shown)"
        return True, text, len(rows), cols
    except Exception as e:
        return False, f"ERROR: {e}", 0, []
    finally:
        con.close()


def schema_of(db_path):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    parts = []
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql IS NOT NULL")]
        counts = {}
        for t in tables:
            try:
                counts[t] = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except Exception:
                counts[t] = "?"
        for (sql, name) in con.execute(
                "SELECT sql, name FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"):
            parts.append(f"{sql}\n-- {counts.get(name, '?')} rows")
    except Exception:
        pass
    finally:
        con.close()
    return "\n\n".join(parts)


def _tool(cid, text):
    return {"role": "tool", "tool_call_id": cid, "content": text}


def solve(task, llm):
    db = task["db_path"]
    user = f"Database schema:\n{schema_of(db)}\n\nQuestion: {task['question']}"
    if task.get("evidence"):
        user += f"\nHint: {task['evidence']}"
    messages = [{"role": "system", "content": SYSTEM},
               {"role": "user", "content": user}]

    best = ""          # last SQL that executed successfully
    last_good = ""     # last run_sql query that executed successfully
    warned = set()     # empty-result SQL already bounced once

    for step in range(MAX_STEPS):
        try:
            if step == MAX_STEPS - 1:
                messages.append({"role": "user", "content":
                    "This is your last step. Call submit now with your best single SELECT query "
                    "for the question - no run_sql, no explanation."})
                msg = llm.chat(messages, tools=SUBMIT_ONLY)
            else:
                msg = llm.chat(messages, tools=TOOLS)
        except Exception:
            break

        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls or None})
        if not calls:
            messages.append({"role": "user", "content":
                "Please call submit with the final SQL query "
                "(test it with run_sql first if you need to)."})
            continue

        returned = None
        for c in calls:
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except Exception:
                args = {}
            name = c["function"].get("name")
            if name == "submit":
                sql = (args.get("sql") or "").strip().rstrip(";").strip()
                if not sql or not _is_select(sql):
                    messages.append(_tool(c["id"], "ERROR: submit needs a non-empty SELECT "
                                               "query in the 'sql' argument. Call submit again."))
                    continue
                ok, out, nrows, cols = execute(db, sql)
                if not ok:
                    messages.append(_tool(c["id"], f"Your final query failed to run:\n{out}\n"
                                                   "Fix it and call submit again."))
                    continue
                if not cols:
                    messages.append(_tool(c["id"], "ERROR: the final query must be a SELECT "
                                               "statement that returns columns. Call submit again."))
                    continue
                best = sql
                if nrows == 0 and sql not in warned and sql not in confirmed_empty:
                    warned.add(sql)
                    messages.append(_tool(c["id"],
                        "Your query runs but returns 0 rows. The question expects data, so a "
                        "filter or join is probably too strict or uses wrong values. Re-read the "
                        "hint, check the real values (SELECT DISTINCT ...), fix the query and "
                        "submit again. If you are certain 0 rows is the correct answer, submit "
                        "this exact same query again to confirm."))
                    continue
                returned = {"sql": sql}
                break
            else:
                query = (args.get("query") or "").strip()
                if not query:
                    messages.append(_tool(c["id"], "ERROR: run_sql needs a 'query' argument."))
                    continue
                if not _is_select(query):
                    messages.append(_tool(c["id"], "ERROR: only SELECT queries are allowed."))
                    continue
                ok, out, _, _ = execute(db, query)
                if ok:
                    last_good = query.rstrip().rstrip(";")
                messages.append(_tool(c["id"], out))
        if returned:
            return returned

    if not best:
        best = last_good if last_good and _is_select(last_good) else "SELECT 1"
    return {"sql": best}