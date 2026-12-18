"""Tool loop with a *verifying* submit tool.

submit runs the candidate SQL: errors, non-SELECTs and suspiciously empty
results are bounced back with a concrete message instead of being accepted.
When the step budget is used up, the executor is forced into one final
submit-only call so an answer query is always produced.

The user message also carries a "Column meanings" block built from the task's
description_dir CSVs (original_column_name, column_name, column_description,
data_format, value_description), so cryptic column names (A11, DOCTYPE, ...)
can be mapped to what the question asks for instead of being guessed.
"""
import csv
import json
import os
import re
import sqlite3
import time

MAX_STEPS = 12

SYSTEM = """You are a careful data analyst. Answer the question with ONE SQLite SELECT query.

Use run_sql to inspect tables and test ideas. Then call submit with the final query.

Rules for the final query:
- Return exactly the columns the question asks for (same order) and nothing else: no extra id, name or ordering columns. If the question asks for several things (a count, then a name, then an average), output one column per asked thing, in that order - re-read the question and tick off every asked item before submitting.
- Never submit an exploration query (e.g. SELECT * FROM one table) as the answer: build the full query the question asks for.
- Follow the Hint/evidence exactly: it tells you which columns to use, what code values mean and which scale to use (fraction vs percent).
- Use the "Column meanings" block to pick columns: it states what each column (even a cryptically named one like A11) contains. Never guess a column's meaning when the block describes it.
- If a table mixes aggregation levels (per-school and per-district rows, per-year and per-month rows), find the type column and filter to the level the question asks for.
- Check filters against the real data first (SELECT DISTINCT col FROM t) instead of guessing values. Place columns often store "City, Country", so "located in India" means col = 'India' OR col LIKE '%, India', never a substring match (Indiana is not India).
- "How many different X" means COUNT(DISTINCT <what identifies X, usually its name>), not COUNT(*) of the rows mentioning X (the same X may appear in many rows).
- If the answer is a text asked for "as one line", turn its line breaks into spaces: REPLACE(col, char(10), ' ').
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


def column_docs(desc_dir, max_lines=220):
    """Summarize the per-table description CSVs as 'table: col: what it holds' blocks."""
    if not desc_dir or not os.path.isdir(desc_dir):
        return ""
    try:
        names = sorted(os.listdir(desc_dir))
    except Exception:
        return ""
    blocks, total = [], 0
    for fn in names:
        if not fn.lower().endswith(".csv"):
            continue
        table = fn[:-4]
        try:
            with open(os.path.join(desc_dir, fn), encoding="utf-8-sig",
                      errors="replace", newline="") as f:
                rows = [r for r in csv.reader(f) if any(c.strip() for c in r)]
        except Exception:
            continue
        if len(rows) < 2:
            continue
        header = [c.strip().lower() for c in rows[0]]

        def field(row, *keys):
            for k in keys:
                if k in header:
                    i = header.index(k)
                    if i < len(row):
                        v = row[i].strip()
                        if v:
                            return v
            return ""

        lines = []
        for r in rows[1:]:
            name = field(r, "original_column_name", "column_name")
            if not name:
                continue
            desc = field(r, "column_description")
            cname = field(r, "column_name")
            text = desc or cname
            if text and text.lower() == name.lower():
                text = ""
            bits = []
            if text:
                bits.append(text)
            fmt = field(r, "data_format")
            if fmt:
                bits.append(f"({fmt})")
            val = field(r, "value_description")
            if val:
                bits.append(f"values: {val}")
            lines.append(f"  {name}: " + (" ".join(bits) if bits else "(no description)"))
        if lines:
            total += len(lines)
            blocks.append(f"{table}:\n" + "\n".join(lines))
        if total > max_lines:
            break
    return "\n\n".join(blocks)


def _tool(cid, text):
    return {"role": "tool", "tool_call_id": cid, "content": text}


def _chat(llm, messages, tools):
    """Deterministic decoding; fall back to the default sampling if unsupported."""
    try:
        return llm.chat(messages, tools=tools, temperature=0)
    except TypeError:
        return llm.chat(messages, tools=tools)


def solve(task, llm):
    db = task["db_path"]
    user = f"Database schema:\n{schema_of(db)}"
    docs = column_docs(task.get("description_dir"))
    if docs:
        user += f"\n\nColumn meanings (what each column contains):\n{docs}"
    user += f"\n\nQuestion: {task['question']}"
    if task.get("evidence"):
        user += f"\nHint: {task['evidence']}"
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": user}]

    best = ""          # last SQL submitted/produced that executed successfully
    last_good = ""     # last run_sql query that executed successfully
    warned = set()     # empty-result SQL already bounced once

    for step in range(MAX_STEPS):
        try:
            if step == MAX_STEPS - 1:
                messages.append({"role": "user", "content":
                    "This is your last step. Call submit now with your best single SELECT query "
                    "for the question - no run_sql, no explanation."})
                msg = _chat(llm, messages, SUBMIT_ONLY)
            else:
                msg = _chat(llm, messages, TOOLS)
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
            name = (c.get("function") or {}).get("name")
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
                best = sql
                if nrows == 0 and sql not in warned:
                    warned.add(sql)
                    messages.append(_tool(c["id"],
                        "Your query runs but returns 0 rows. An empty answer is rarely right: "
                        "check the column meanings, your filters and join keys "
                        "(SELECT DISTINCT col FROM t shows the real values). "
                        "If empty really is the answer, call submit with this query again."))
                    continue
                messages.append(_tool(c["id"], f"Accepted ({nrows} row(s))."))
                returned = sql
            elif name == "run_sql":
                q = (args.get("query") or "").strip().rstrip(";").strip()
                if not q:
                    messages.append(_tool(c["id"], "ERROR: run_sql needs a query."))
                    continue
                ok, out, nrows, cols = execute(db, q)
                if ok:
                    last_good = q
                    messages.append(_tool(c["id"], out if out.strip() else "(no rows)"))
                else:
                    messages.append(_tool(c["id"], out))
            else:
                messages.append(_tool(c["id"], f"ERROR: unknown tool {name!r}. "
                                                "Use run_sql or submit."))
        if returned is not None:
            return {"sql": returned}

    return {"sql": best or last_good or "SELECT 1"}