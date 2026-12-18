"""A bounded SQL agent. GLM owns the policy, SQLite supplies the observations."""

import csv
import json
import re
import sqlite3
import time
from pathlib import Path

POLICY = json.loads(Path(__file__).with_name("policy.json").read_text())


def compact(v, limit=100):
    text = " ".join(str(v or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def quote(s):
    return '"' + s.replace('"', '""') + '"'


def docs(directory):
    out = {}
    if directory:
        for file in sorted(Path(directory).glob("*.csv")):
            try:
                with file.open(encoding="utf-8-sig", errors="replace", newline="") as f:
                    for row in csv.DictReader(f):
                        name = row.get("original_column_name") or row.get("column_name")
                        if not name:
                            continue
                        desc = row.get("column_description") or row.get("column_name") or ""
                        vals = row.get("value_description") or ""
                        out[file.stem.casefold(), name.strip().casefold()] = (
                            desc.strip(),
                            vals.strip(),
                        )
            except (OSError, csv.Error):
                continue
    return out


def words(s):
    return set(re.findall("[a-z0-9]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", s).lower())) - {
        "and",
        "the",
        "for",
        "are",
        "from",
        "has",
        "was",
        "can",
        "with",
        "what",
        "that",
        "does",
        "all",
        "how",
        "give",
        "which",
    }


def execute(con, sql, seconds=9):
    sql = sql.strip().rstrip(";").strip() if isinstance(sql, str) else ""
    if not re.match(r"(?is)^(select|with)\b", sql):
        return {"sql": sql, "error": "Expected a single SELECT or WITH query"}
    deadline = time.monotonic() + seconds
    con.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(501)
        out = {
            "sql": sql,
            "columns": [c[0] for c in cur.description or []],
            "count": len(rows) if len(rows) <= 500 else "500+",
            "sample": [
                [compact(str(v), 70) if isinstance(v, (str, bytes)) else v for v in row[:12]]
                for row in rows[:5]
            ],
        }
        if len(rows) <= 500 and len(cur.description or []) > 0:
            out["distinct_rows"] = len(set(rows))
        return out
    except (sqlite3.Error, ValueError, OverflowError) as exc:
        return {"sql": sql, "error": str(exc)[:300]}
    finally:
        con.set_progress_handler(None, 0)


def tool(name, description, **properties):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(properties)},
        },
    }


DRAFT = tool(
    "test_answer",
    "Write a complete SQLite answer, then isolate the uncertain data assumptions with independent SELECT probes.",
    answer_columns={
        "type": "string",
        "description": "Requested columns in order, unit of aggregation, precision and tie handling.",
    },
    sql={
        "type": "string",
        "description": "The complete proposed final SQL result for the stated question.",
    },
    probes={
        "type": "array",
        "items": {"type": "string"},
        "maxItems": 3,
        "description": "Short, targeted SQLite queries about uncertain data, joins, or comparisons. Do not repeat the answer.",
    },
)
SUBMIT = tool(
    "submit",
    "Return exactly the requested columns with all required conditions.",
    check={
        "type": "string",
        "description": "A brief observation about the rows returned by the draft and any correction required.",
    },
    sql={"type": "string", "description": "Complete SQLite query, ready for execution. No commentary."},
)


def value_hints(values, termset, full):
    """Choose compact examples, giving priority to literal phrases in the question."""
    scored = {}
    for value in values:
        if value is None or isinstance(value, bytes):
            continue
        text = str(value).strip()
        if not text or len(text) > 110 or text in scored:
            continue
        overlap = len(words(text) & termset)
        exact = bool(len(text) > 2 and text.lower() in full)
        scored[text] = (int(exact), overlap)
    chosen = sorted(scored, key=scored.get, reverse=True)
    count = min(5, len(chosen)) if len(chosen) <= 7 else 2
    examples = [repr(x) if len(x) < 55 else repr(x[:48] + "…") for x in chosen[:count]]
    if any(v is None for v in values):
        examples.append("NULL")
    if any(isinstance(v, str) and not v.strip() for v in values):
        examples.append("''")
    return ",".join(examples), bool(chosen and any(scored[chosen[0]]))


def catalog(con, task):
    metadata = docs(task.get("description_dir"))
    full = (task["question"] + " " + (task.get("evidence") or "")).lower()
    terms = words(full)
    items = []
    tables = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    for (table,) in tables:
        name = quote(table)
        fields = con.execute(f"PRAGMA table_info({name})").fetchall()
        relations = con.execute(f"PRAGMA foreign_key_list({name})").fetchall()
        samples = con.execute(f"SELECT * FROM {name} LIMIT 160").fetchall()
        n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        keys = {row[3]: f"{row[2]}.{row[4]}" for row in relations}
        summary = []
        weight = 2 * len(terms & words(table))
        for idx, col, kind, _, _, pk in fields:
            desc, vals = metadata.get((table.casefold(), col.casefold()), ("", ""))
            if desc.lower() == col.lower():
                desc = ""
            label = f"{col} {kind}"
            if pk:
                label += " PK"
            if col in keys:
                label += " -> " + keys[col]
            values = [row[idx] for row in samples]
            hint, hit = value_hints(values, terms, full)
            relevant = bool(words(col + " " + desc + " " + vals[:160]) & terms) or hit
            weight += int(relevant)
            if desc or vals:
                label += ": " + compact(desc + " " + vals, 175 if relevant else 66)
            if hint and (relevant or not pk):
                label += " e.g. " + hint
            summary.append((col, label, relevant or pk or col in keys))
        items.append((weight, table, n, summary))
    chunks = []
    for weight, table, n, lines in sorted(items, key=lambda row: -row[0]):
        header = f"TABLE {quote(table)} ({n} rows)"
        brief = ", ".join(label if selected else col for col, label, selected in lines)
        detail = "\n".join(label for _, label, _ in lines)
        if POLICY["schema"] == "focused" and len(detail) > 1800:
            detail = brief
        if len(detail) > 4900 or sum(map(len, chunks)) + len(detail) > 12500:
            detail = brief if len(brief) < 4500 else ", ".join(col for col, _, _ in lines)
        chunks.append(header + "\n" + detail)
    return "\n\n".join(chunks)


def ask(llm, skill, user, temperature, limit):
    msg = llm.chat(
        [{"role": "system", "content": POLICY["system"]}, {"role": "user", "content": user}],
        tools=[skill],
        temperature=temperature,
        max_tokens=limit,
        reasoning={"enabled": False},
        tool_choice={"type": "function", "function": {"name": skill["function"]["name"]}},
    )
    args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
    if not isinstance(args, dict):
        raise ValueError("Missing function arguments")
    return args


def suspicious(result):
    return "error" in result or not result.get("count") or result.get("sample") == [[None]]


def solve(task, llm):
    con = sqlite3.connect(Path(task["db_path"]).as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        request = "Question: " + task["question"] + "\nEvidence: " + str(task.get("evidence") or "")
        context = (
            request
            + "\n\nSQLite schema. Actual samples are not exhaustive. PK means primary key and arrows give foreign keys.\n"
            + catalog(con, task)
            + "\n\n"
            + request
        )
        try:
            draft = ask(llm, DRAFT, context + "\n" + POLICY["draft"], 0.25, 1550)
        except Exception:
            draft = {}
        first = execute(con, draft.get("sql"))
        probes = draft.get("probes") or []
        rows = (
            [execute(con, q, seconds=6) for q in probes[:3] if isinstance(q, str)]
            if isinstance(probes, list)
            else []
        )
        best = first.get("sql", "") if "error" not in first else ""
        strategy = POLICY["strategy"]
        simple = not re.search(
            r"(?i)\b(join|group|having|distinct|union|except|intersect|over|with|case)\b", best
        )
        if not suspicious(first) and simple and strategy == "conditional" and not rows:
            return {"sql": best, "decision": "simple", "probes": len(rows)}
        observation = json.dumps(
            {"intended": draft.get("answer_columns"), "answer": first, "data_checks": rows},
            ensure_ascii=False,
        )
        prompt = (
            context
            + "\nResults from a proposed solution, which may be wrong:\n"
            + observation[:4800]
            + "\n"
            + POLICY["verify"]
        )
        if strategy == "duel":
            prompt += (
                "\nConsider the meaning of the question independently before accepting any candidate."
            )
        prompt += "\nSubmit one complete SQLite query. Use exactly the requested fields in order. Check actual values, tie rules, units and arithmetic."
        original = best
        used = 0
        for k in range(2):
            try:
                chosen = ask(llm, SUBMIT, prompt, 0.12 if not k else 0.38, 1650)
                used += 1
                check = execute(con, chosen.get("sql"))
            except Exception as exc:
                check = {"error": str(exc)[:180]}
            if "error" not in check and (not suspicious(check) or not best):
                best = check["sql"]
            if not suspicious(check):
                break
            prompt += (
                "\nRe-examine your submission. Fix the execution error or check whether this result is truly empty.\n"
                + json.dumps(check, ensure_ascii=False)[:1100]
            )
        return {
            "sql": best,
            "probes": len(rows),
            "draft_error": first.get("error"),
            "decision": "revised" if best != original else "unchanged",
            "answers": used,
        }
    finally:
        con.close()
