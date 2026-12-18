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


def tool(name, arg, description):
    return {"type":"function","function":{"name":name,"description":description,
            "parameters":{"type":"object","properties":{arg:{"type":"string"}},"required":[arg]}}}


INSPECT = tool("run_sql","query","Run a read-only query to see example data or test your answer.")
SUBMIT = tool("submit","sql","Submit one complete SQLite SELECT as the final answer.")
MAX_STEPS = 6


def ask(llm, messages, final, fast=False):
    params = {"temperature":.25,"max_tokens":4800}
    if fast:
        params.update(reasoning={"enabled":False},max_tokens=1700)
    try:
        msg = llm.chat(messages, tools=[SUBMIT] if final else [INSPECT,SUBMIT], **params)
        if not isinstance(msg,dict):
            return {}, []
        calls = [c for c in (msg.get("tool_calls") or []) if isinstance(c,dict) and isinstance(c.get("function"),dict) and c.get("id")]
        return msg,calls
    except Exception:
        return {},[]


def argument(call):
    try:
        a=json.loads(call["function"].get("arguments") or "{}")
        if isinstance(a,dict):
            return a.get("sql") or a.get("query") or ""
    except (ValueError,TypeError):
        pass
    return ""


def suspicious(out):
    return (not out.get("count") or out.get("sample") in ([[None]],[[0]]) or
            out.get("distinct_rows",1) != out.get("count") or
            bool(re.search(r"\b(?:SUM|AVG|COUNT|GROUP|LIMIT|ROUND)\b",out.get("sql",""),re.I)))


def solve(task,llm):
    con = sqlite3.connect(Path(task["db_path"]).resolve().as_uri()+"?mode=ro",uri=True)
    con.execute("PRAGMA query_only=ON")
    try:
        question = "Question\n"+task["question"]+"\nEvidence\n"+(task.get("evidence") or "(none)")
        base = ("SQLite schema (PK means primary key, -> means foreign key)\n"+
                digest(con,task,POLICY["schema"])+"\n"+question)
        system = {"role":"system","content":POLICY["system"]+"\n"+POLICY["draft"]}
        messages = [system,{"role":"user","content":base}]
        attempts, seen, answer, last, warned, failures = [],{},None,None,set(),0
        for step in range(MAX_STEPS):
            final = step==MAX_STEPS-1 or failures>0
            if final:
                messages.append({"role":"user","content":"Submit the complete final SELECT now. "+POLICY["verify"]})
            msg,calls = ask(llm,messages,final,fast=failures>0)
            if not calls:
                failures += 1
                text = msg.get("content") or ""
                found = re.search(r"(?is)(?:^```(?:sql)?\s*|^\s*)((?:SELECT|WITH)\b.*?)\s*(?:```|$)",text)
                if found:
                    out = execute(con,found[1])
                    if "error" not in out:
                        answer = out
                        break
                continue
            messages.append({"role":"assistant","content":msg.get("content") or "","tool_calls":calls})
            for call in calls:
                q = argument(call)
                key = q.strip().rstrip(";") if isinstance(q,str) else ""
                repeat = key in seen
                out = seen.setdefault(key,execute(con,key)) if not repeat else seen[key]
                result = {k:v for k,v in out.items() if k!="sql"}
                note = ""
                if "error" not in out:
                    if call["function"].get("name")=="submit":
                        if (not out.get("count") or out.get("sample")==[[None]]) and key not in warned and not final:
                            warned.add(key)
                            note="This has no result or a NULL scalar. Check assumptions, or submit again to confirm."
                            last=out
                        else:
                            answer=out
                    else:
                        last=out
                        attempts.append(out)
                        if repeat or step>=MAX_STEPS-3:
                            note="No more exploration is needed. Submit your complete answer now."
                messages.append({"role":"tool","tool_call_id":call["id"],"content":json.dumps(result,default=str)[:1150]+" "+note})
            if answer:
                break
        if answer is None:
            msg,calls=ask(llm,messages+[{"role":"user","content":"Use submit for the complete answer now."}],True,True)
            if calls:
                out=execute(con,argument(calls[0]))
                if "error" not in out:
                    answer=out
        answer = answer or last or {"sql":""}
        best,stage = answer,"draft"
        mode = POLICY["strategy"]
        if answer["sql"] and (mode!="conditional" or suspicious(answer)):
            observations = json.dumps(attempts[-2:]+[answer],default=str)[:3600]
            if mode=="duel":
                _,alts = ask(llm,[system,{"role":"user","content":base+"\nSubmit a complete query."}],True,True)
                alt = execute(con,argument(alts[0])) if alts else {}
                if (alt.get("count"),alt.get("sample"))==(answer.get("count"),answer.get("sample")):
                    return {"sql":answer["sql"],"draft":answer["sql"],"stage":"agree","changed":False}
                observations += "\nAlternative\n"+json.dumps(alt,default=str)[:1400]
            review = base+"\nQueries and results, last query is the candidate.\n"+observations+"\n"+POLICY["verify"]
            _,calls = ask(llm,[{"role":"system","content":"Review a SQLite answer. Use submit for the complete final query. Keep the proposed answer if there is no specific mistake."},
                                {"role":"user","content":review}],True,True)
            if calls:
                second = execute(con,argument(calls[0]))
                if "error" not in second and (second.get("count") or not best.get("count")):
                    best,stage = second,"review"
        return {"sql":best["sql"], "draft":answer["sql"],"stage":stage, "probes":len(attempts),
                "changed":best["sql"]!=answer["sql"],"empty_turns":failures}
    finally:
        con.close()
