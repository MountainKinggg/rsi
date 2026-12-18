"""Collect input diversity and compare neighboring unit tests with pristine behavior."""

import ast
import json
from pathlib import Path


def location(before, first, last, after=None):
    text = before.splitlines()
    nodes = [
        n
        for n in ast.walk(ast.parse(before))
        if isinstance(n, ast.FunctionDef) and n.lineno <= first <= last <= n.end_lineno
    ]
    if not nodes:
        return None
    node = min(nodes, key=lambda n: n.end_lineno - n.lineno)
    if after:
        import difflib

        changed = [
            (i, j)
            for kind, i, j, _, _ in difflib.SequenceMatcher(
                None, text, after.splitlines(), autojunk=False
            ).get_opcodes()
            if kind != "equal"
        ]
        if changed:
            first = max(node.lineno, changed[0][0] + 1)
            last = min(node.end_lineno, max(first, changed[-1][1]))
    source = (
        text[node.lineno - 1][:170]
        + "\n"
        + "\n".join(text[max(node.lineno, first - 6) : last + 3])[:1550]
    )
    return {"function": node.name, "source": source, "start": first, "end": last}


def summary(events):
    return json.dumps(
        [
            {
                k: str(v)[-170:]
                for k, v in event.items()
                if k in ("target", "idea", "error", "outcome", "ratio")
            }
            for event in events
        ]
    )[-2400:]


def adjacent(task, invoke, file, before, after, cache):
    test = file.parent / "tests" / ("test_" + file.name)
    name = str(test.relative_to(Path(task["repo_dir"])))
    if not test.is_file() or name in task["test_files"]:
        return {"status": "not applicable"}
    options = ["bin/test", "--no-subprocess", "--no-colors", name]
    if name not in cache:
        file.write_text(before)
        try:
            cache[name] = invoke(task, options, 45)[0]
        finally:
            file.write_text(after)
    if not cache[name]:
        return {"status": "pristine failed or timed out"}
    ok, out = invoke(task, options, 45)
    if not ok:
        return {"status": "failed", "failure": out[-450:] or "nonzero status"}
    return {"status": "passed"}


REVIEW = {
    "type": "function",
    "function": {
        "name": "review",
        "description": "Flag a specific regression supported by the edit.",
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["keep", "repair"]},
                "issue": {
                    "type": "string",
                    "description": "One concrete valid input or caller behavior that the edit breaks. Empty when none.",
                },
            },
            "required": ["verdict", "issue"],
        },
    },
}


def review_edit(llm, target, diff):
    """Independent executor call with the diff only. Return a concrete objection or an empty string."""
    system = """Review a Python optimization for backwards compatibility. Request repair if a specific valid input,
    exception, extension hook or return value breaks. Look for lost conversions, changed argument types,
    false shortcuts, new restrictions on valid objects and treating unknowns as false. Check the fallback.
    If there is no concrete failing case, keep the edit. Avoid speculative warnings or stylistic feedback."""
    prompt = f"Function {target['function']} in original library:\n{target['source']}\nProposed change:\n{diff}"
    try:
        msg = llm.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            temperature=0.2,
            tools=[REVIEW],
            tool_choice={"type": "function", "function": {"name": "review"}},
            reasoning={"enabled": False},
            max_tokens=600,
        )
        result = json.loads(msg["tool_calls"][0]["function"]["arguments"])
        if result["verdict"] == "repair" and result["issue"]:
            return str(result["issue"])[:240]
    except (ValueError, KeyError, TypeError, IndexError):
        pass
    return ""
