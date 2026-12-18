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


def propose(llm, path, change, workload, target, avoid=()):
    messages = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": f"Call {target['function']} in {path}. Original snippet:\n{target['source']}\n"
            f"Proposed patch:\n{change[:1900]}\nExample use:\n{workload[:700]}\n"
            "Exercise the named method DIRECTLY, even for private methods. "
            "Simple constructors may immediately simplify or cache the result; bypass evaluation "
            "where appropriate. For symbolic code include one ordinary numeric input, an unconstrained "
            "symbol, an input with assumptions and at least one nontrivial composite expression. "
            "Use explicit Symbol('x') or similar names, never undefined variables. Call constructors via the "
            "class name and use module.function for unexported functions. Include a nested function application. "
            + (
                f"These examples rarely reached the changed function: {avoid}. Try more direct calls."
                if avoid
                else ""
            ),
        },
    ]
    try:
        msg = llm.chat(
            messages,
            tools=[TOOL],
            temperature=0.78 if avoid else 0.34,
            reasoning={"enabled": False},
            max_tokens=1400,
            tool_choice={"type": "function", "function": {"name": "examples"}},
        )
        items = json.loads(msg["tool_calls"][0]["function"]["arguments"])["calls"]
        return list(dict.fromkeys(i for i in items[:7] if isinstance(i, str) and 0 < len(i) < 220))
    except (KeyError, TypeError, ValueError, IndexError):
        return []


def expand(calls):
    """Vary generated constructor arguments to exercise cases that would simplify away."""
    import copy

    result = []
    for raw in calls:
        try:
            tree = ast.parse(raw, mode="eval")
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "__new__"
            ):
                node.func = node.func.value
                if node.args and ast.dump(node.args[0]) == ast.dump(node.func):
                    node.args = node.args[1:]
        result.append(ast.unparse(tree))
    calls = result.copy()
    # A nested expression can carry a name both as a symbol and as a function.
    # Add a compound input instead of probing only atoms of a single type.
    for raw in calls[:4]:
        tree = ast.parse(raw, mode="eval")
        names = [
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and n.value.isidentifier()
            and len(n.value) < 12
        ]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args or not isinstance(node.func, ast.Name):
                continue
            if node.func.id not in ("Symbol", "Function", "symbols"):
                continue
            fn = names[0] if names else "g"
            node.func = ast.Call(
                func=ast.Name(id="Function", ctx=ast.Load()), args=[ast.Constant(fn)], keywords=[]
            )
            node.args = [ast.Name(id="t", ctx=ast.Load())]
            node.keywords = []
            result.append(ast.unparse(tree))
            break
    for s in calls:
        try:
            original = ast.parse(s, mode="eval")
            node = next(
                v
                for v in ast.walk(original)
                if isinstance(v, ast.Call)
                and isinstance(v.func, ast.Name)
                and v.func.id[:1].isupper()
                and 2 <= len(v.args) <= 4
                and not any(k.arg == "evaluate" for k in v.keywords)
            )
        except (StopIteration, SyntaxError):
            continue
        node.keywords.append(ast.keyword(arg="evaluate", value=ast.Constant(False)))
        result.append(ast.unparse(original))
        args = copy.deepcopy(node.args)
        for i in range(min(2, len(args))):
            node.args = copy.deepcopy(args)
            node.args[i] = ast.Call(
                func=ast.Name(id="Symbol", ctx=ast.Load()),
                args=[ast.Constant("review_var")],
                keywords=[],
            )
            result.append(ast.unparse(original))
        if len(result) >= 28:
            break
    return list(dict.fromkeys(result))[:28]


def compare(task, invoke, file, before, after, calls, target):
    if not calls:
        return {"tested": 0}
    calls = expand(calls)
    relative = file.relative_to(Path(task["repo_dir"])).with_suffix("")
    name = ".".join(relative.parts)
    args = [
        str(Path(__file__).resolve()),
        name,
        json.dumps(calls),
        str(target["start"]),
        str(target["end"]),
    ]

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
        hit = [k for k, v in original.items() if v["hit"]]
        changed_calls = [k for k in hit if changed.get(k, {}).get("digest") != original[k]["digest"]]
        if changed_calls:
            repeat = check()
            changed_calls = [k for k in changed_calls if repeat.get(k) == original[k]]
    finally:
        file.write_text(after)
    result = {"tested": sum(not original[k]["text"].startswith("raises ") for k in hit), "calls": calls}
    if changed_calls:
        k = changed_calls[0]
        result.update(
            mismatch=k,
            original=original[k]["text"],
            patched=changed.get(k, {}).get("text", "raised or unsupported"),
        )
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
        from sympy.core.function import UndefinedFunction

        origin = getattr(fn, "__module__", "") or ""
        if not (
            origin == "sympy" or origin.startswith("sympy.") or isinstance(fn, UndefinedFunction)
        ) or getattr(fn, "__name__", "") in (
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
    scope = {**vars(module), **vars(sympy), "module": module, "sympy": sympy, "sy": sympy, "sp": sympy}
    for name in ("f", "g", "h"):
        scope.setdefault(name, sympy.Function(name))
    import hashlib
    from sympy.core.cache import clear_cache

    for name in ("x", "y", "z", "a", "b", "n", "t"):
        scope.setdefault(name, sympy.Symbol(name))
    file = module.__file__
    first, last = map(int, sys.argv[3:5])

    def trace(frame, event, arg):
        global hit
        if event == "call":
            return trace if frame.f_code.co_filename == file else None
        if event == "line" and first <= frame.f_lineno <= last:
            hit = True
        return trace

    out = {}
    for s in json.loads(sys.argv[2]):
        clear_cache()
        hit = False
        try:
            expr = ast.parse(s, mode="eval").body
            sys.settrace(trace)
            try:
                v = calculate(expr, scope)
                label = type(v).__name__ + " " + repr(v)
            except Exception as exc:
                label = "raises " + type(exc).__name__
            finally:
                sys.settrace(None)
            if not re.search(r" at 0x[0-9a-f]+>", label):
                out[s] = dict(
                    text=label[:140], digest=hashlib.sha256(label.encode()).hexdigest(), hit=hit
                )
        except Exception:
            continue
    print("@@CHECK@@" + json.dumps(out))
