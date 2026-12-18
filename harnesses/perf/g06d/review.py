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
