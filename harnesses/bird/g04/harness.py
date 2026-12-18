"""Tool loop with a *verifying* submit tool.

submit runs the candidate SQL: errors, non-SELECTs and suspiciously empty
results are bounced back with a concrete message instead of being accepted.
When the step budget is used up, the executor is forced into one final
submit-only call so an answer query is always produced.

The user message carries:
- the database schema,
- a "Column meanings" block built from the task's description_dir CSVs,
- a "Column values" profile of the low-cardinality columns (their real
  codes and NULL markers), so filters and IS NOT NULL checks are grounded
  in the data instead of guessed.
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
- Return exactly the columns the question asks for (same order) and nothing else.
- Never submit an exploration query (e.g. SELECT * FROM one table): build the full query.
- Follow the Hint exactly: it names the columns, the code meanings and the scale. If it gives a formula (e.g. count/enrollment * 100), write that formula with those columns; do not substitute a pre-computed column with a different scale.
- Pick columns from the "Column meanings" block; never guess what a column holds when the block describes it.
- Filter with the exact values shown in the "Column values" block, not with guesses.
- A column marked (has NULLs) can contain unknowns: when the question counts only real values or must not match missing ones, add IS NOT NULL (or exclude the missing marker, e.g. '-', '' , 'negative') for that column.
- Numbers stored in a TEXT column (or mixed with words): compare with CAST(col AS REAL), never by string comparison.
- "How many different X" counts DISTINCT X (the card name, the customer, the power), not the printings/rows; counts over a join must not multiply rows - use COUNT(DISTINCT ...) on the entity the question asks about.
- Percentages: 100.0 * part / total. Round only when the question says so.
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


def profile_of(db_path, max_lines=70, seconds=12):
    """List the real values of low-cardinality columns (with NULL markers).

    Grounds the filters in the data: the exact codes ('-', '+', 'F', ...),
    which columns hold NULLs, and which TEXT columns hold numbers mixed with
    words ('negative'), instead of leaving those to guesswork.
    """
    lines = []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        return ""
    deadline = time.time() + seconds
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql IS NOT NULL")]
        for t in tables:
            if len(lines) >= max_lines or time.time() > deadline:
                break
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except Exception:
                continue
            if not n or n > 200000:
                continue
            try:
                cols = [(r[1], r[2]) for r in con.execute(f'PRAGMA table_info("{t}")')]
            except Exception:
                continue
            for cname, ctype in cols:
                if len(lines) >= max_lines or time.time() > deadline:
                    break
                lc = (cname or "").lower()
                if any(k in lc for k in ("id", "code", "uuid", "number", "date")):
                    continue
                try:
                    d = con.execute(
                        f'SELECT COUNT(DISTINCT "{cname}") FROM "{t}"').fetchone()[0]
                except Exception:
                    continue
                if not d or d > 8:
                    continue
                try:
                    rows = con.execute(
                        f'SELECT "{cname}", COUNT(*) FROM "{t}" GROUP BY "{cname}" '
                        f'ORDER BY 2 DESC').fetchall()
                except Exception:
                    continue
                if not rows:
                    continue
                nulls = sum(c for v, c in rows if v is None)
                tag = " (has NULLs)" if nulls else ""
                vals = ", ".join(f"{v!r}x{c}" for v, c in rows[:8])
                lines.append(f"  {t}.{cname} [{ctype or '?'}]{tag}: {vals}")
    except Exception:
        pass
    finally:
        try:
            con.close()
        except Exception:
            pass
    return "\n".join(lines)


def _tool(cid, text):
    return {"role": "tool", "tool_call_id": cid, "content": text}


def solve(task, llm):
    db = task["db_path"]
    user = f"Database schema:\n{schema_of(db)}"
    docs = column_docs(task.get("description_dir"))
    if docs:
        user += f"\n\nColumn meanings (what each column contains):\n{docs}"
    prof = profile_of(db)
    if prof:
        user += ("\n\nColumn values (the real contents of columns with few distinct values; "
                 "'None' means NULL):\n" + prof)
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
