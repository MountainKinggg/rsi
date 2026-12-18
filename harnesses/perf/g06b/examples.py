"""Compare library behavior on small independent examples proposed by the executor."""

import ast
import json
import re
import sys
from pathlib import Path

TOOL = {
    "type": "function",
    "function": {
        "name": "examples",
        "description": "Suggest short calls to the edited API with independent, small inputs to compare before and after.",
        "parameters": {
            "type": "object",
            "required": ["calls"],
            "properties": {
                "calls": {"type": "array", "minItems": 4, "maxItems": 7, "items": {"type": "string"}}
            },
        },
    },
}

SYSTEM = """You are reviewing a library optimization. Return 6 tiny Python expressions to catch a
semantic regression. These will be evaluated on pristine and patched code. Available names are
from sympy import * and module (the edited module). Write one direct expression per example,
no imports, variables, setup or assertions. Prefer the actual edited function, method or constructor;
use its public entry point if easier. Cover a realistic input and edge cases that could reveal a
difference in behavior: non-standard numeric types, symbolic unknowns, boundary cases, repeated
arguments and special values. Use small inputs. Try to exercise removed checks and new shortcuts.
Avoid random, IO, introspection, dynamic evaluation and large computations."""


def propose(llm, path, change, workload):
    messages = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": f"Workload for context only:\n{workload[:1200]}\nEdited file: {path}\nChanges:\n{change[:2400]}",
        },
    ]
    try:
        msg = llm.chat(
            messages,
            tools=[TOOL],
            temperature=0.2,
            reasoning={"enabled": False},
            max_tokens=1400,
            tool_choice={"type": "function", "function": {"name": "examples"}},
        )
        items = json.loads(msg["tool_calls"][0]["function"]["arguments"])["calls"]
        return list(dict.fromkeys(i for i in items[:7] if isinstance(i, str) and 0 < len(i) < 220))
    except (KeyError, TypeError, ValueError, IndexError):
        return []


def compare(task, invoke, file, before, after, calls):
    if not calls:
        return {"tested": 0}
    relative = file.relative_to(Path(task["repo_dir"])).with_suffix("")
    name = ".".join(relative.parts)
    args = [str(Path(__file__).resolve()), name, json.dumps(calls)]

    def check():
        ok, output = invoke(task, args, 20)
        if ok:
            for line in output.splitlines()[::-1]:
                if line.startswith("@@CHECK@@"):
                    return json.loads(line[9:])
        return {}

    changed = check()
    file.write_text(before)
    try:
        original = check()
        if not original or not changed:
            return {"tested": 0}
        changed_calls = [k for k, answer in original.items() if changed.get(k) != answer]
        if changed_calls:
            repeat = check()
            changed_calls = [k for k in changed_calls if repeat.get(k) == original[k]]
    finally:
        file.write_text(after)
    result = {"tested": len(original)}
    if changed_calls:
        k = changed_calls[0]
        result.update(mismatch=k, original=original[k], patched=changed.get(k))
    return result


def calculate(node, scope):
    """Interpret just names, literals, container syntax and small library calls."""
    import operator

    if isinstance(node, ast.Constant) and isinstance(node.value, (bool, str, int, float, type(None))):
        return node.value
    if isinstance(node, ast.Name) and not node.id.startswith("_"):
        return scope[node.id]
    if isinstance(node, ast.Attribute) and "__" not in node.attr:
        value = getattr(calculate(node.value, scope), node.attr)
        if not callable(value) and hasattr(value, "__path__"):
            raise ValueError("module traversal")
        return value
    if isinstance(node, ast.Call):
        fn = calculate(node.func, scope)
        origin = getattr(fn, "__module__", "") or ""
        if not (origin == "sympy" or origin.startswith("sympy.")) or getattr(fn, "__name__", "") in (
            "lambdify",
            "sympify",
            "parse_expr",
            "preview",
            "plot",
            "autowrap",
            "codegen",
        ):
            raise ValueError("unsupported call")
        return fn(
            *(calculate(n, scope) for n in node.args),
            **{kw.arg: calculate(kw.value, scope) for kw in node.keywords if kw.arg},
        )
    if isinstance(node, (ast.Tuple, ast.List)):
        return (tuple if isinstance(node, ast.Tuple) else list)(calculate(n, scope) for n in node.elts)
    if isinstance(node, ast.Dict):
        return {calculate(k, scope): calculate(v, scope) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -calculate(node.operand, scope)
    if isinstance(node, ast.BinOp):
        op = {
            ast.Add: operator.add,
            ast.Sub: operator.sub,
            ast.Mult: operator.mul,
            ast.Div: operator.truediv,
        }[type(node.op)]
        return op(calculate(node.left, scope), calculate(node.right, scope))
    raise ValueError("unsupported expression")


if __name__ == "__main__":
    import importlib

    sys.path.insert(0, str(Path.cwd()))
    import sympy

    module = importlib.import_module(sys.argv[1])
    scope = {**vars(sympy), "module": module, "sympy": sympy}
    out = {}
    for s in json.loads(sys.argv[2]):
        try:
            v = calculate(ast.parse(s, mode="eval").body, scope)
            label = type(v).__name__ + " " + repr(v)
            if not re.search(r" at 0x[0-9a-f]+>", label):
                out[s] = label[:150]
        except Exception:
            continue
    print("@@CHECK@@" + json.dumps(out))
