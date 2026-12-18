"""A bounded SQL agent. GLM owns the policy, SQLite supplies the observations."""

import csv
import hashlib
import base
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


def execute(con, sql, seconds=9, capture=None):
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
            if capture is not None:
                capture.append(set(rows))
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


AUDIT = tool(
    "audit_query",
    "Check the proposed answer and ask SQLite to test the most consequential uncertainty.",
    target={
        "type": "string",
        "description": "Requested columns in order, which records to count once, and any units.",
    },
    issue={
        "type": "string",
        "enum": [
            "consistent",
            "projection",
            "filter",
            "multiplicity",
            "missing",
            "calculation",
            "incomplete",
        ],
    },
    concern={
        "type": "string",
        "description": "One specific discrepancy with the request, or an assumption that needs a check.",
    },
    probes={
        "type": "array",
        "items": {"type": "string"},
        "maxItems": 4,
        "description": "Up to four short diagnostic SQLite SELECT statements. Use [] when confident.",
    },
)
RESOLVE = tool(
    "resolve_query",
    "Decide whether a correction is supported, then give the full corrected SQL if needed.",
    evidence={
        "type": "string",
        "description": "The observation or explicit user requirement that justifies the decision.",
    },
    decision={"type": "string", "enum": ["keep", "correct"]},
    sql={
        "type": "string",
        "description": "Complete SQLite answer when correcting. Use an empty string to keep.",
    },
)


class Watch:
    """Remember whether the first solver actually submitted its selected SQL."""

    def __init__(self, llm):
        self.client = llm
        self.submitted = set()
        self.steps = 0

    def chat(self, *args, **kwargs):
        answer = self.client.chat(*args, **kwargs)
        self.steps += 1
        for call in answer.get("tool_calls") or []:
            try:
                f = call["function"]
                if f["name"] == "submit":
                    self.submitted.add(json.loads(f["arguments"])["sql"].strip().rstrip(";").strip())
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        return answer


def review(con, task, llm, first, tracker):
    submitted = first in tracker.submitted
    rows = []
    current = execute(con, first, capture=rows)
    doubt = not submitted or suspicious(current)
    if POLICY["strategy"] == "conditional" and not doubt and tracker.steps < 8:
        return first, "short"
    request = "Question: " + task["question"] + "\nEvidence: " + str(task.get("evidence") or "")
    schema = catalog(con, task)
    context = (
        "SQLite schema with sample values. Examples are not exhaustive. PK is a primary key. Arrows indicate foreign keys.\n"
        + schema
        + "\n\n"
        + request
    )
    observation = (
        "\n\n"
        + (
            "Submitted answer"
            if submitted
            else "Unfinished solution. A diagnostic query may have been returned when the solver ran out of steps"
        )
        + " and its observed output:\n"
        + json.dumps(current, ensure_ascii=False)
    )
    prompt = context if POLICY["strategy"] == "duel" else context + observation
    audit = ask(llm, AUDIT, prompt + "\n\n" + POLICY["draft"], 0.15, 900)
    probes = audit.pop("probes", [])
    checks = (
        [execute(con, q, seconds=5) for q in probes[:4] if isinstance(q, str) and q.strip()]
        if isinstance(probes, list)
        else []
    )
    if not doubt and not checks and audit.get("issue") == "consistent" and POLICY["strategy"] != "duel":
        return first, "consistent"
    summary = json.dumps({"initial_check": audit, "observations": checks}, ensure_ascii=False)
    conclusion = ask(
        llm,
        RESOLVE,
        context + observation + "\n\n" + summary + "\n" + request + "\n" + POLICY["verify"],
        0.15,
        1400,
    )
    if conclusion.get("decision") != "correct" or not (conclusion.get("evidence") or "").strip():
        return first, "keep"
    trial = execute(con, conclusion.get("sql"), capture=rows)
    if suspicious(trial):
        return first, "invalid"
    if trial["sql"] == first or (len(rows) == 2 and rows[0] == rows[1]):
        return first, "equivalent"
    return trial["sql"], "revised"


def solve(task, llm):
    tracker = Watch(llm)
    original = base.solve(task, tracker)["sql"]
    sql, action = original, "fallback"
    try:
        con = sqlite3.connect(Path(task["db_path"]).as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            sql, action = review(con, task, llm, original, tracker)
        finally:
            con.close()
    except Exception:
        # A review error must never discard a completed first-stage answer.
        pass
    return {
        "sql": sql,
        "original_sha256": hashlib.sha256(original.encode()).hexdigest(),
        "review": action,
        "submitted": original in tracker.submitted,
    }
