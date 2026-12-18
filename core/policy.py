"""Ask GLM to author a portable strategy for the instrumented executor.

Only the policy is copied into the runnable candidate. The proposal, training
examples and decision history stay outside its directory.
"""

import json
import random
import re
import shutil
from collections import Counter

from . import llm
from .evidence import records
from .paths import HARNESSES, HISTORY, ROOT
from .runner import atomic_json

PROMPTS = ROOT / "improver" / "prompts"
RECIPES = ROOT / "improver" / "recipes"
TEXT = {"type": "string"}


def obj(**fields):
    return {
        "type": "object",
        "properties": fields,
        "additionalProperties": False,
        "required": list(fields),
    }


def options(*items):
    return {"type": "string", "enum": list(items)}


SCHEMAS = {
    "perf": obj(
        system=TEXT,
        stop_at={"type": "number", "minimum": 2, "maximum": 15},
        attempts={
            "type": "array",
            "minItems": 3,
            "maxItems": 5,
            "items": obj(focus=options("entry", "total", "self", "mixed"), instruction=TEXT),
        },
    ),
    "bird": obj(
        system=TEXT,
        draft=TEXT,
        verify=TEXT,
        strategy=options("review", "conditional", "duel"),
        schema=options("compact", "focused"),
    ),
}


def check(value, schema):
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) != set(schema["properties"]):
            raise ValueError("incorrect policy keys")
        for key, sub in schema["properties"].items():
            check(value[key], sub)
    elif kind == "array":
        if not isinstance(value, list) or not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError("incorrect number of attempts")
        for v in value:
            check(v, schema["items"])
    elif kind == "number":
        if type(value) not in (int, float) or not schema["minimum"] <= value <= schema["maximum"]:
            raise ValueError("invalid threshold")
    elif (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 2400
        or value not in schema.get("enum", [value])
    ):
        raise ValueError("invalid instruction")


def training_evidence(bench, source, split):
    if split != bench.train_split:
        raise ValueError("Only the training split can guide a new policy")
    rows = records(f"{bench.name}-{source}-{split}-r1")
    if set(rows) != set(bench.splits[split]):
        raise ValueError("training IDs do not match")
    counts = Counter((r.get("grade") or {}).get("why", r["status"]) for r in rows.values())
    failures = [i for i in sorted(rows) if rows[i]["score"] < 1]
    random.Random(2026).shuffle(failures)
    examples = []
    for i in failures[:12]:
        r = rows[i]
        grade = r.get("grade") or {}
        item = {"calls": r.get("calls"), "score": r["score"], "outcome": grade.get("why", r["status"])}
        if bench.name == "bird":
            q = bench.rows[i]
            item.update(
                question=q["question"][:360],
                evidence=(q["evidence"] or "")[:180],
                prediction=(grade.get("sql") or "")[:520],
                reference=q["SQL"][:520],
            )
        else:
            info = bench.insts[i]
            solution = bench.gold[info["instance_id"]].get("patch", "")
            delta = "\n".join(
                line
                for line in solution.splitlines()
                if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
            )
            result = r.get("result") or {}
            events = (
                result.get("events", grade.get("summary", ""))
                if isinstance(result, dict)
                else grade.get("summary", "")
            )
            item.update(
                workload=info["workload"][:750],
                observation=str(events)[:720],
                reference_change=delta[:1400],
            )
        examples.append(item)
    return {"source": source, "outcomes": dict(counts), "examples": examples}


def propose(bench, source, candidate, feedback=None):
    name = bench.name
    if not re.fullmatch("g[0-9]{2,3}", candidate):
        raise ValueError("candidate must be a generation name")
    logdir = HISTORY / name / "policies"
    logdir.mkdir(parents=True, exist_ok=True)
    log = logdir / (candidate + ".json")
    schema = obj(diagnosis=TEXT, prediction=TEXT, policy=SCHEMAS[name])
    if log.exists():
        saved = json.loads(log.read_text())
        if (
            saved.get("source") != source
            or saved.get("candidate") != candidate
            or "policy" not in saved.get("proposal", {})
        ):
            raise ValueError("Existing design belongs to another parent or search mode")
        check(saved["proposal"], schema)
        return saved["proposal"]
    training = training_evidence(bench, source, bench.train_split)
    system = (PROMPTS / "policy.md").read_text() + "\n" + (PROMPTS / f"policy-{name}.md").read_text()
    context = {"training": training, "prior": feedback or []}
    messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(context)}]
    spec = {
        "type": "function",
        "function": {
            "name": "propose_policy",
            "description": "Propose one measurable policy.",
            "parameters": schema,
        },
    }
    errors = []
    for _ in range(3):
        msg, usage = llm.chat(
            "improver",
            {
                "messages": messages,
                "tools": [spec],
                "max_tokens": 12800,
                "tool_choice": {"type": "function", "function": {"name": "propose_policy"}},
            },
            tag=f"design-{name}-{candidate}",
            timeout=360,
        )
        try:
            proposal = json.loads(msg["tool_calls"][0]["function"]["arguments"])
            check(proposal, schema)
            raw = json.dumps(proposal["policy"])
            if any(
                re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", raw, re.I)
                for w in bench.forbidden_words()
            ):
                raise ValueError("policy contains a benchmark identifier")
        except (IndexError, KeyError, ValueError, TypeError) as exc:
            errors.append(str(exc))
            messages.append({"role": "user", "content": f"Retry with one valid function call. {exc}"})
            continue
        atomic_json(
            log,
            {
                "candidate": candidate,
                "source": source,
                "prompt": system,
                "context": context,
                "proposal": proposal,
                "usage": usage,
                "errors": errors,
            },
        )
        return proposal
    raise ValueError(f"GLM did not submit a valid policy: {errors}")


def build(bench, candidate, proposal):
    dest = HARNESSES / bench.name / candidate
    if dest.exists():
        if (dest / "policy.json").exists() and json.loads(
            (dest / "policy.json").read_text()
        ) == proposal["policy"]:
            return dest
        raise FileExistsError(dest)
    shutil.copytree(RECIPES / bench.name, dest, ignore=shutil.ignore_patterns("__pycache__"))
    atomic_json(dest / "policy.json", proposal["policy"])
    return dest
