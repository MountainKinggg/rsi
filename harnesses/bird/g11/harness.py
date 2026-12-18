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


def catalog(con, task):
    """Attach observed values to the actual schema, preserving hints from the CSV dictionary."""
    metadata = docs(task.get("description_dir"))
    terms = words(task["question"] + " " + (task.get("evidence") or ""))
    tables = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    descriptions = []
    for (table,) in tables:
        name = quote(table)
        fields = con.execute(f"PRAGMA table_info({name})").fetchall()
        keys = con.execute(f"PRAGMA foreign_key_list({name})").fetchall()
        sample = con.execute(f"SELECT * FROM {name} LIMIT 40").fetchall()
        lines = [f"TABLE {name}"]
        for idx, column, kind, _, _, pk in fields:
            label = f" {column} {kind}" + (" PK" if pk else "")
            desc, vals = metadata.get((table.casefold(), column.casefold()), ("", ""))
            overlap = bool(terms & words(column + " " + desc + " " + vals[:220]))
            if desc.strip().casefold() != column.casefold() and desc:
                label += " | " + compact(desc, 260 if overlap or POLICY["schema"] == "focused" else 134)
            if vals:
                label += " | " + compact(vals, 360 if overlap else 175)
            observed = list(
                dict.fromkeys(
                    repr(r[idx])[:48]
                    for r in sample
                    if r[idx] is not None and not isinstance(r[idx], bytes)
                )
            )
            if sample and any(r[idx] is None for r in sample):
                label += " | may be NULL"
            if observed and not pk and (overlap or len(observed) <= 8 or POLICY["schema"] == "compact"):
                observed.sort(key=lambda t: -len(words(t) & terms))
                label += " | e.g. " + ", ".join(observed[: 4 if overlap else 2])
            lines.append(label)
        if keys:
            lines.append(" Foreign keys: " + ", ".join(f"{r[3]} -> {r[2]}.{r[4]}" for r in keys))
        descriptions.append("\n".join(lines))
    return "\n\n".join(descriptions)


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


PLAN = tool(
    "design_query",
    "Specify the intended result and resolve ambiguities with up to three diagnostic SELECTs.",
    output_columns={"type": "array", "items": {"type": "string"}},
    grain={
        "type": "string",
        "description": "Entity per result row. State any aggregation and tie rule.",
    },
    constraints={
        "type": "string",
        "description": "Exact tables, join keys, filter meanings and units.",
    },
    probes={"type": "array", "items": {"type": "string"}, "maxItems": 3},
)
ANSWER = tool(
    "submit",
    "Supply the final SELECT query for this question, without any additional output columns.",
    sql={"type": "string"},
)


def ask(llm, prompt, skill):
    msg = llm.chat(
        [{"role": "system", "content": POLICY["system"]}, {"role": "user", "content": prompt}],
        tools=[skill],
        temperature=0.15,
        max_tokens=2100,
        reasoning={"enabled": False},
        tool_choice={"type": "function", "function": {"name": skill["function"]["name"]}},
    )
    args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
    if not isinstance(args, dict):
        raise ValueError("Invalid arguments")
    return args


def solve(task, llm):
    con = sqlite3.connect(Path(task["db_path"]).as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        question = "\nQuestion: " + task["question"] + "\nEvidence: " + str(task.get("evidence") or "")
        base = (
            "SQLite tables, column notes and non-exhaustive samples:\n" + catalog(con, task) + question
        )
        try:
            plan = ask(llm, base + "\n" + POLICY["draft"], PLAN)
            probes = plan.pop("probes", [])
        except Exception:
            plan, probes = {}, []
        results = (
            [execute(con, x) for x in probes[:3] if isinstance(x, str)]
            if isinstance(probes, list)
            else []
        )
        user = (
            base
            + "\nDraft specification (verify against the question): "
            + json.dumps(plan, ensure_ascii=False)[:1000]
            + "\nDiagnostics: "
            + json.dumps(results, ensure_ascii=False)[:3700]
            + "\n"
            + POLICY["verify"]
            + question
            + "\nCall submit with the complete final SQL."
        )
        best = ""
        repaired = False
        for attempt in range(2):
            try:
                args = ask(llm, user, ANSWER)
                checked = execute(con, args.get("sql"))
            except Exception as exc:
                checked = {"error": str(exc)[:160]}
            if "error" not in checked:
                old = best
                suspicious = checked["count"] == 0 or checked["sample"] == [[None]]
                if not suspicious or not old:
                    best = checked["sql"]
                if not suspicious and POLICY["strategy"] == "conditional":
                    break
            if attempt == 0:
                repaired = True
                user += (
                    "\nYour candidate executed as follows: "
                    + json.dumps(checked, ensure_ascii=False)[:2400]
                    + "\nCorrect errors, filters or grain only where necessary. Preserve the query if already correct. Return submit."
                )
        return {"sql": best, "probes": len(results), "second_check": repaired}
    finally:
        con.close()
