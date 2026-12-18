"""Tool loop with a verifying submit tool.

The user message carries the database schema, a "Column meanings" block from
the task's description CSVs, and a "column values" section listing the actual
distinct values (with row counts, NULL included) of every low-cardinality
TEXT/INTEGER column, so filters are chosen against real data instead of guessed
from the question's wording (admission markers, record-type codes, ...).

submit runs the candidate SQL: errors, non-SELECTs, suspiciously empty results
and ROUND() calls the question never asked for are bounced back with a
concrete message; a resubmission of the same query is accepted. When the step
budget is used up the executor is forced into one final submit-only call, so
an answer query is always produced.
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
- Return exactly the columns the question asks for (same order) and nothing else: no extra id, name or ordering columns.
- Never submit an exploration query (e.g. SELECT * FROM one table) as the answer: build the full query the question asks for.
- Follow the Hint/evidence exactly: it tells you which columns to use, what code values mean and which scale to use (fraction vs percent).
- Use the "Column meanings" block to pick columns: it states what each column (even a cryptically named one like A11) contains. Never guess a column's meaning when the block describes it.
- The schema also lists the actual values of columns that have few distinct values (row counts included, NULL = value missing). Pick filter values from that list: the question's wording may name only one code while the column holds several (markers, record types).
- If a table mixes aggregation levels (per-school and per-district rows, per-year and per-month rows), find the type column and filter to the level the question asks for.
- Join fan-out: joining a one-to-many table duplicates rows and inflates COUNT/SUM/AVG. If you only need to CHECK a related fact (ownership, existence), use `x IN (SELECT ...)` or EXISTS instead of a join, or COUNT(DISTINCT x) when counting entities over a many-to-many join.
- Numbers stored as TEXT do not compare correctly as strings: use CAST(col AS REAL) for numeric ranges, and remember such columns can also hold words or NULL.
- Check filters against the real data first (SELECT DISTINCT col FROM t) instead of guessing values.
- Round only where the question explicitly asks for it; otherwise return the exact unrounded value. Match the question's scale (percent vs fraction).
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

ROUND_WORDS = ("round", "decimal", "nearest", "whole", "integer")


def _is_select(q):
    return bool(re.match(r"(?is)\s*(with|select)\b", q or ""))


def _wants_rounding(text):
    t = (text or "").lower()
    return any(w in t for w in ROUND_WORDS)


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


def _fmt_val(v):
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return str(v)
    return repr(v)


def _value_lines(con, tables, counts, max_vals=8, max_tables_rows=100000,
                 max_cols=45, max_lines=70, max_per_table=10, deadline=None):
    """Distinct values (with counts, NULL included) of low-cardinality columns."""
    lines = []
    try:
        for t in tables:
            if len(lines) >= max_lines or (deadline and time.time() > deadline):
                break
            n = counts.get(t)
            if not n or n > max_tables_rows:
                continue
            try:
                info = list(con.execute(f'PRAGMA table_info("{t}")'))
            except Exception:
                continue
            scanned = 0
            for r in info:
                if len(lines) >= max_lines or scanned >= max_cols or scanned >= max_per_table:
                    break
                if deadline and time.time() > deadline:
                    return lines
                cname = r[1] or ""
                ctype = (r[2] or "").upper()
                low = cname.lower()
                if not cname or not any(k in ctype for k in ("TEXT", "INT", "CHAR", "BOOL")):
                    continue
                if low == "id" or low.endswith("_id") or "uuid" in low:
                    continue  # keys are hardly ever useful filter values
                try:
                    rows = con.execute(
                        f'SELECT "{cname}", COUNT(*) FROM "{t}" GROUP BY 1 '
                        f'ORDER BY COUNT(*) DESC LIMIT {max_vals + 1}').fetchall()
                except Exception:
                    continue
                scanned += 1
                if 0 < len(rows) <= max_vals:
                    vals = ", ".join(f"{_fmt_val(v)}({c})" for v, c in rows)
                    lines.append(f'{t}.{cname}: {vals}')
    except Exception:
        pass
    return lines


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
                counts[t] = None
        for (sql, name) in con.execute(
                "SELECT sql, name FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"):
            parts.append(f"{sql}\n-- {counts.get(name, '?')} rows")
        vlines = _value_lines(con, tables, counts, deadline=time.time() + 3.0)
        if vlines:
            parts.append(
                "Actual values of columns with few distinct values "
                "(count of rows in parentheses; NULL means the value is missing):\n"
                + "\n".join(vlines))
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


def solve(task, llm):
    db = task["db_path"]
    question = task.get("question") or ""
    user = f"Database schema:\n{schema_of(db)}"
    docs = column_docs(task.get("description_dir"))
    if docs:
        user += f"\n\nColumn meanings (what each column contains):\n{docs}"
    user += f"\n\nQuestion: {question}"
    if task.get("evidence"):
        user += f"\nHint: {task['evidence']}"
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": user}]

    best = ""          # last SQL submitted that executed successfully
    last_good = ""     # last run_sql query that executed successfully
    warned = set()     # SQL already bounced once (empty result / rounding)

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

        submitted = None
        for c in calls:
            cid = c.get("id")
            try:
                args = json.loads((c.get("function") or {}).get("arguments") or "{}")
            except Exception:
                args = {}
            if not isinstance(args, dict):
                args = {}
            name = (c.get("function") or {}).get("name")

            if name == "submit":
                sql = (args.get("sql") or "").strip().rstrip(";").strip()
                if not sql or not _is_select(sql):
                    messages.append(_tool(cid,
                        "ERROR: submit needs one SELECT query that answers the question "
                        "(not an exploration query). Send the full answer query."))
                    continue
                ok, text, nrows, cols = execute(db, sql)
                if not ok:
                    messages.append(_tool(cid,
                        f"Your query failed to run:\n{text}\n"
                        "Fix the error and submit again."))
                    continue
                best = sql
                if nrows == 0 and sql not in warned:
                    warned.add(sql)
                    messages.append(_tool(cid,
                        "Your query returns 0 rows. Check the filters against the real values "
                        "listed in the schema and the Column meanings block (codes often differ "
                        "from the question's wording), and check the joins. "
                        "If 0 rows really is the answer, resubmit the same query."))
                    continue
                if (not _wants_rounding(question + " " + (task.get("evidence") or ""))
                        and re.search(r"\bROUND\s*\(", sql, re.I) and sql not in warned):
                    warned.add(sql)
                    messages.append(_tool(cid,
                        "The question does not ask for rounding, but your query uses ROUND(). "
                        "Return the exact unrounded value: remove ROUND() and resubmit. "
                        "If you are sure the rounding is required, resubmit the same query."))
                    continue
                messages.append(_tool(cid,
                    f"Accepted. Your query returns {nrows} row(s), "
                    f"columns: {', '.join(cols)}.\n{text}"))
                submitted = sql

            elif name == "run_sql":
                query = (args.get("query") or "").strip()
                if not query:
                    messages.append(_tool(cid, "ERROR: run_sql needs a query."))
                    continue
                ok, text, nrows, cols = execute(db, query, max_rows=12)
                if ok:
                    last_good = query
                    messages.append(_tool(cid, text))
                else:
                    messages.append(_tool(cid, text))
            else:
                messages.append(_tool(cid,
                    "ERROR: unknown tool. Use run_sql to test a query or submit to finish."))

        if submitted:
            return {"sql": submitted}

    return {"sql": best or last_good or "SELECT 1"}