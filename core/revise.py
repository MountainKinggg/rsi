"""Focused mode for the original unrestricted-in-scope harness editor."""

import ast
import json
import re
from . import llm
from .paths import HISTORY, HARNESSES, ROOT
from .policy import obj, TEXT, check, training_evidence
from .runner import atomic_json


def revise(bench, parent, candidate, history):
    if bench.name != "bird" or not re.fullmatch(r"g\d{2,3}", candidate):
        raise ValueError("Expected a SQL generation")
    dst = HARNESSES / "bird" / candidate
    log = HISTORY / "bird" / "policies" / f"{candidate}.json"
    log.parent.mkdir(exist_ok=True, parents=True)
    source = (HARNESSES / "bird" / parent / "harness.py").read_text()
    context = {
        "source": source,
        "training": training_evidence(bench, parent, bench.train_split),
        "experiments": history,
    }
    schema = obj(
        diagnosis=TEXT,
        prediction=TEXT,
        change=TEXT,
        edits={"type": "array", "minItems": 1, "maxItems": 5, "items": obj(old=TEXT, new=TEXT)},
    )
    tool = {
        "type": "function",
        "function": {
            "name": "edit_candidate",
            "description": "Apply the complete set of string replacements and propose the candidate.",
            "parameters": schema,
        },
    }
    system = (ROOT / "improver" / "prompts" / "revise.md").read_text()
    messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(context)}]
    errors = []
    for _ in range(2):
        if log.exists():
            saved = json.loads(log.read_text())
            if (
                saved.get("parent") != parent
                or saved.get("candidate") != candidate
                or "edits" not in saved.get("proposal", {})
            ):
                raise ValueError("Existing design belongs to another parent or search mode")
            proposal = saved["proposal"]
        else:
            msg, usage = llm.chat(
                "improver",
                {
                    "messages": messages,
                    "tools": [tool],
                    "max_tokens": 26000,
                    "tool_choice": {"type": "function", "function": {"name": "edit_candidate"}},
                },
                tag=f"design-bird-{candidate}",
                timeout=420,
            )
        try:
            if not log.exists():
                if not msg.get("tool_calls"):
                    raise ValueError("No edit received. Return exactly one edit_candidate tool call.")
                proposal = json.loads(msg["tool_calls"][0]["function"]["arguments"])
            check(proposal, schema)
            updated = source
            for edit in proposal["edits"]:
                old, new = edit["old"], edit["new"]
                if updated.count(old) != 1:
                    raise ValueError(f"Expected one occurrence of {old[:70]!r}")
                updated = updated.replace(old, new)
            tree = ast.parse(updated)
            if updated == source:
                raise ValueError("No change")
            if any(
                re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", updated)
                for w in bench.forbidden_words()
            ):
                raise ValueError("No database-specific changes")
            if re.search(r"question_id|instance_id|db_id", updated):
                raise ValueError("No task-specific references")
            if any(
                isinstance(n, (ast.Import, ast.ImportFrom)) and ast.unparse(n) not in source
                for n in ast.walk(tree)
            ):
                raise ValueError("Reuse the source imports")
        except (SyntaxError, KeyError, IndexError, ValueError, TypeError) as exc:
            if log.exists():
                raise
            errors.append(str(exc))
            messages.append(
                {"role": "user", "content": "Retry with a complete valid edit. " + str(exc)}
            )
            continue
        if not log.exists():
            atomic_json(
                log,
                {
                    "candidate": candidate,
                    "parent": parent,
                    "prompt": system,
                    "context": context,
                    "proposal": proposal,
                    "usage": usage,
                    "errors": errors,
                },
            )
        import shutil

        if not dst.exists():
            shutil.copytree(
                HARNESSES / "bird" / parent,
                dst,
                ignore=shutil.ignore_patterns("__pycache__", "FROZEN.json"),
            )
        path = dst / "harness.py"
        if not path.is_file() or path.read_text() not in (source, updated):
            raise FileExistsError(path)
        if path.read_text() != updated:
            path.write_text(updated)
        return proposal
    raise ValueError(errors)
