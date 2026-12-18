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
    return text if len(text)<=limit else text[:limit-1]+"…"


def quote(s):
    return '"' + s.replace('"','""') + '"'


def docs(directory):
    out = {}
    if directory:
        for file in sorted(Path(directory).glob("*.csv")):
            try:
                with file.open(encoding="utf-8-sig",errors="replace",newline="") as f:
                    for row in csv.DictReader(f):
                        name = row.get("original_column_name") or row.get("column_name")
                        if not name:
                            continue
                        desc = row.get("column_description") or row.get("column_name") or ""
                        vals = row.get("value_description") or ""
                        out[file.stem.casefold(), name.strip().casefold()] = (desc.strip(),vals.strip())
            except (OSError,csv.Error):
                continue
    return out


def words(s):
    return set(re.findall("[a-z0-9]{3,}",re.sub(r"([a-z])([A-Z])",r"\1 \2",s).lower()))-{
        "and","the","for","are","from","has","was","can","with","what","that","does","all","how","give","which"}


def digest(con, task, style):
    """Keep names, declared types and foreign keys even when the annotation budget runs out."""
    info = docs(task.get("description_dir"))
    terms = words(task["question"] + " " + (task.get("evidence") or ""))
    layout, notes = [],[]
    tables = [row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        tab = quote(table)
        cols = con.execute(f"PRAGMA table_info({tab})").fetchall()
        fks = {r[3]:str(r[2])+"."+str(r[4]) for r in con.execute(f"PRAGMA foreign_key_list({tab})")}
        rows = con.execute(f"SELECT * FROM {tab} LIMIT 5").fetchall()
        fields = []
        for idx, name, kind, required, _, pk in cols:
            desc, values = info.get((table.casefold(), name.casefold()),("",""))
            typ = kind.upper().split("(")[0]
            field = f"{name} {typ}" + (" PK" if pk else "") + ("->"+fks[name] if name in fks else "")
            fields.append(field)
            hits = len(terms & words(name+" "+desc+" "+values[:180]))
            examples = list(dict.fromkeys(repr(row[idx])[:38] for row in rows
                                         if row[idx] is not None and not isinstance(row[idx], bytes)))
            details = []
            if words(desc)-words(name)-{"unique","identifier","identification","name","number"}:
                details.append(compact(desc,120 if hits else 63))
            if values:
                details.append(compact(values,190 if hits or style=="focused" else 74))
            if examples and not pk and (not fks.get(name) or hits) and (style=="compact" or hits):
                details.append("e.g. "+", ".join(examples[:2 if hits else 1]))
            if details:
                rank = (hits*3 + bool(values) + bool(desc) + bool(terms & words(name))*3)
                notes.append((rank, f"{table}.{name}  "+"  ".join(details)))
        layout.append(f"{table}("+", ".join(fields)+")")
    schema = "\n".join(layout)
    limit = max(1350, 7100-len(schema))
    included = []
    for _, note in sorted(notes,key=lambda e:-e[0]):
        if len(note)+1<=limit:
            included.append(note)
            limit -= len(note)+1
    return schema+"\nColumn notes and example values (not exhaustive)\n"+"\n".join(included)


def execute(con, sql, seconds=9):
    sql = sql.strip().rstrip(";").strip() if isinstance(sql,str) else ""
    if not re.match(r"(?is)^(select|with)\b",sql):
        return {"sql":sql,"error":"Expected a single SELECT or WITH query"}
    deadline = time.monotonic()+seconds
    con.set_progress_handler(lambda: time.monotonic()>deadline,10000)
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(501)
        out = {"sql":sql,"columns":[c[0] for c in cur.description or []],
               "count":len(rows) if len(rows)<=500 else "500+",
               "sample":[[compact(str(v),70) if isinstance(v,(str,bytes)) else v for v in row[:12]]
                         for row in rows[:5]]}
        if len(rows)<=500 and len(cur.description or [])>0:
            out["distinct_rows"] = len(set(rows))
        return out
    except (sqlite3.Error,ValueError,OverflowError) as exc:
        return {"sql":sql,"error":str(exc)[:300]}
    finally:
        con.set_progress_handler(None,0)


def ask(llm, text, draft):
    fields = {"sql":{"type":"string","description":"A single complete final SQLite SELECT, no markdown."}}
    if draft:
        fields["probes"] = {"type":"array","items":{"type":"string"},"maxItems":2,
                            "description":"Zero to two short SELECTs to clarify literals or assumptions in the candidate."}
    spec = {"name":"draft" if draft else "submit","description":"Submit the complete query.",
            "parameters":{"type":"object","properties":fields,"required":["sql"]}}
    try:
        msg = llm.chat([{"role":"system","content":POLICY["system"]},
                        {"role":"user","content":text}],
                       tools=[{"type":"function","function":spec}],
                       tool_choice={"type":"function","function":{"name":spec["name"]}},
                       temperature=.15, reasoning={"enabled":False}, max_tokens=1600)
        args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
        if isinstance(args,dict) and isinstance(args.get("sql"),str):
            return args
    except Exception:
        pass
    return {}


def solve(task,llm):
    con = sqlite3.connect(Path(task["db_path"]).resolve().as_uri()+"?mode=ro",uri=True)
    con.execute("PRAGMA query_only=ON")
    try:
        base = ("SQLite schema (PK is primary key, -> is a foreign key)\n"+digest(con,task,POLICY["schema"])+
                "\nQuestion\n"+task["question"]+"\nEvidence\n"+(task.get("evidence") or "(none)"))
        draft = ask(llm,base+"\n"+POLICY["draft"],True)
        first = execute(con,draft.get("sql"))
        probes = draft.get("probes")
        checks = [execute(con,q,4) for q in probes[:2]] if isinstance(probes,list) else []
        mode = POLICY["strategy"]
        need_review = (mode!="conditional" or "error" in first or not first.get("count") or checks or
                       re.search(r"\b(?:JOIN|COUNT|SUM|AVG|GROUP|LIMIT|MAX|MIN)\b",first["sql"],re.I))
        best, stage = first,"draft"
        evidence = [first]+checks
        if mode=="duel" and "error" not in first:
            other = execute(con,ask(llm,base+"\n"+POLICY["draft"],False).get("sql"))
            if (other.get("count"),other.get("sample")) == (first.get("count"),first.get("sample")):
                need_review = False
            evidence.append(other)
        if need_review:
            review = base+"\nQuery and read-only results\n"+json.dumps(evidence,default=str)[:4300]+"\n"+POLICY["verify"]
            second = execute(con,ask(llm,review,False).get("sql"))
            if "error" not in second:
                best,stage = second,"review"
            elif "error" in first:
                repair = base+"\nCorrect these SQLite errors and submit the full final SELECT.\n"+json.dumps([first,second])[:2000]
                third = execute(con,ask(llm,repair,False).get("sql"))
                if "error" not in third:
                    best,stage = third,"repair"
        return {"sql":best["sql"],"draft":first["sql"],"stage":stage,"probes":len(checks),
                "initial_error":first.get("error"),"changed":first["sql"]!=best["sql"]}
    finally:
        con.close()
