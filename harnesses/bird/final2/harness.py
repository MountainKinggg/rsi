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


CHALLENGE = tool(
    "challenge_result",
    "Only challenge a query when a specific part of the request or a data observation indicates a defect.",
    contract={
        "type": "string",
        "description": "What the requested output should contain, including grain and edge cases. One sentence.",
    },
    finding={
        "type": "string",
        "enum": [
            "sound",
            "incomplete",
            "wrong_output",
            "wrong_population",
            "wrong_grain",
            "wrong_math",
            "wrong_representation",
        ],
    },
    evidence={
        "type": "string",
        "description": "The precise phrase or data observation that contradicts the original. Use an empty string for sound.",
    },
    sql={
        "type": "string",
        "description": "A complete corrected answer that preserves working clauses. Use an empty string for sound.",
    },
    probe={
        "type": "string",
        "description": "A single diagnostic SELECT to decide the disputed assumption, or an empty string.",
    },
)
DECIDE = tool(
    "resolve_challenge",
    "Adjudicate the observed difference and choose one complete answer.",
    observation={
        "type": "string",
        "description": "One concrete result or requirement that supports this choice.",
    },
    choice={"type": "string", "enum": ["original", "alternative", "repair"]},
    correction={
        "type": "string",
        "description": "For repair only, supply one complete corrected query. For either existing answer use an empty string.",
    },
)


def profiles(con, sql):
    """Profile referenced fields without requiring any particular schema or a join parser."""
    from collections import Counter

    names = set(re.findall(r"\w+", sql.casefold()))
    out = []
    tables = con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for (name,) in tables:
        if name.casefold() not in names and quote(name).casefold() not in sql.casefold():
            continue
        cols = [
            r[1]
            for r in con.execute(f"PRAGMA table_info({quote(name)})")
            if r[1].casefold() in names or quote(r[1]).casefold() in sql.casefold()
        ]
        if not cols:
            continue
        cols = cols[:20]
        items = con.execute(
            "SELECT " + ", ".join(map(quote, cols)) + " FROM " + quote(name) + " LIMIT 2048"
        ).fetchall()
        for col, values in zip(cols, zip(*items)):
            known = [v for v in values if v is not None]
            kinds = Counter(type(v).__name__ for v in known)
            counts = Counter(known)
            empty = sum(isinstance(v, str) and not v.strip() for v in known)
            duplicate = len(known) - len(counts)
            null = len(values) - len(known)
            zeros = counts.get(0, 0)
            flags = [
                f"null={null}",
                f"blank={empty}",
                f"zero={zeros}",
                f"distinct non-null={len(counts)}/{len(known)}",
            ]
            if counts and (len(counts) < 20 or empty or "str" in kinds or len(kinds) > 1):
                top = [compact(repr(k), 40) + "(" + str(n) + ")" for k, n in counts.most_common(4)]
                flags.append("frequent=" + ", ".join(top))
            priority = (null > 0 or empty > 0 or len(kinds) > 1, duplicate > 0)
            out.append((priority, f"{name}.{col} [{'/'.join(kinds)}] " + ", ".join(flags)))
    lines = [s for _, s in sorted(out, key=lambda p: p[0], reverse=True)]
    return "\n".join(lines[:22])[:2550]


class Watch:
    """Capture only executed SQLite observations available to the solver."""

    def __init__(self, llm):
        self.client = llm
        self.submitted = set()
        self.steps = 0
        self.queries = {}
        self.results = {}

    def chat(self, messages, **kwargs):
        for m in messages:
            if m.get("role") == "tool":
                ident = m.get("tool_call_id")
                if ident in self.queries:
                    self.results[ident] = (
                        self.queries[ident][:285] + " -> " + compact(m.get("content"), 260)
                    )
        answer = self.client.chat(messages, **kwargs)
        self.steps += 1
        for c in answer.get("tool_calls") or []:
            try:
                f = c["function"]
                params = json.loads(f["arguments"])
                if f["name"] == "submit":
                    self.submitted.add(params["sql"].strip().rstrip(";").strip())
                elif f["name"] == "run_sql":
                    self.queries[c["id"]] = params["query"].strip()
            except (ValueError, KeyError, AttributeError, TypeError):
                continue
        return answer


def review(con, task, llm, first, tracker):
    rows, alternate = [], []
    current = execute(con, first, capture=rows)
    submitted = first in tracker.submitted
    doubt = not submitted or suspicious(current)
    if POLICY["strategy"] == "conditional" and not doubt and tracker.steps <= 5 and len(first) < 220:
        return first, "short"
    request = "Question: " + task["question"] + "\nEvidence: " + str(task.get("evidence") or "")
    context = (
        "Read-only SQLite. PK means primary key. Arrows indicate foreign keys. Sample values are not exhaustive.\n"
        + catalog(con, task)
        + "\n\n"
        + request
    )
    state = (
        "Original submitted SQL"
        if submitted
        else "Unfinished. This was only an exploration query and may not answer the question"
    )
    observed = (
        "\n\n"
        + state
        + " and execution:\n"
        + json.dumps(current, ensure_ascii=False)
        + "\nApproximate profiles on up to 2048 records per referenced table. Samples cannot establish absence or unique keys.\n"
        + profiles(con, first)
    )
    observations = list(tracker.results.values())
    if observations:
        observed += "\nPrior SQLite checks, abbreviated:\n" + "\n".join(observations[-3:])
    prompt = context + ("" if POLICY["strategy"] == "duel" else observed)
    suggestion = ask(llm, CHALLENGE, prompt + "\n" + request + "\n" + POLICY["draft"], 0.18, 1500)
    if not doubt and POLICY["strategy"] != "duel" and suggestion.get("finding") == "sound":
        return first, "sound"
    alt = execute(con, suggestion.get("sql"), capture=alternate)
    if first == alt["sql"] or (rows and alternate and rows == alternate):
        return first, "equivalent"
    if not doubt and not suggestion.get("evidence") and suspicious(alt):
        return first, "no_evidence"
    extra = execute(con, suggestion["probe"], seconds=5) if suggestion.get("probe") else None
    data = {
        "required_output": suggestion.get("contract"),
        "possible_defect": suggestion.get("evidence"),
        "alternative_and_output": alt,
        "discriminating_check": extra,
    }
    resolution = ask(
        llm,
        DECIDE,
        context
        + observed
        + "\n"
        + json.dumps(data, ensure_ascii=False)
        + "\n"
        + request
        + "\n"
        + POLICY["verify"],
        0.1,
        1450,
    )
    if not (resolution.get("observation") or "").strip():
        return first, "keep"
    if resolution.get("choice") == "alternative" and not suspicious(alt):
        return alt["sql"], "alternate"
    if resolution.get("choice") != "repair":
        return first, "keep"
    repaired = execute(con, resolution.get("correction"), capture=rows)
    if suspicious(repaired):
        return first, "invalid"
    if repaired["sql"] == first or (len(rows) == 2 and rows[0] == rows[1]):
        return first, "equivalent"
    return repaired["sql"], "repaired"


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
