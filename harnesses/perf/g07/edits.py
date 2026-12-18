"""Request a constrained body edit and reject changes to the surrounding module or API."""

import ast
import difflib
import json


def propose(llm, system, prompt, tool, temperature):
    """Use a structured edit for every attempt. An unconstrained turn often hits the token limit."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]

    msg = llm.chat(
        messages,
        tools=[tool],
        temperature=temperature,
        max_tokens=2600,
        reasoning={"enabled": False},
        tool_choice={"type": "function", "function": {"name": "replace_lines"}},
    )
    return json.loads(msg["tool_calls"][0]["function"]["arguments"])


def interface(text):
    """Compare module/class state and signatures while permitting function-body replacements."""
    tree = ast.parse(text)

    def strip(node):
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                item.body = []
            elif isinstance(item, ast.ClassDef):
                strip(item)

    strip(tree)
    return ast.dump(tree)


def lost_conversion(before, after):
    """Catch replacing argument conversion with raw values sent to an extension hook."""

    def forwarded(src):
        for n in ast.walk(ast.parse(src)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                for a in n.args:
                    if isinstance(a, ast.Starred):
                        yield n.func.id, a.value

    original = list(forwarded(before))
    converted = {
        (name, ast.dump(op.generators[0].iter))
        for name, op in original
        if isinstance(op, (ast.ListComp, ast.GeneratorExp)) and isinstance(op.elt, ast.Call)
    }
    prior = {(name, ast.dump(op)) for name, op in original}
    return any((name, ast.dump(op)) in converted - prior for name, op in forwarded(after))


def check(before, after):
    if ast.dump(ast.parse(before)) == ast.dump(ast.parse(after)):
        raise ValueError("No code change. Replace hot operations, not comments.")
    if interface(before) != interface(after):
        raise ValueError(
            "Edit only an existing function body. No new global state, methods, decorators or signature changes."
        )

    def risky(src):
        marks = []
        for n in ast.walk(ast.parse(src)):
            if isinstance(n, (ast.Global, ast.Nonlocal)):
                marks.append(ast.dump(n))
            if (
                isinstance(n, ast.Attribute)
                and "cache" in n.attr.lower()
                and isinstance(n.ctx, ast.Store)
            ):
                marks.append(ast.dump(n))
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) in (
                "lru_cache",
                "cache",
                "cacheit",
            ):
                marks.append(ast.dump(n))
        return sorted(marks)

    if unsafe_retry(before, after):
        raise ValueError(
            "A new local assigned inside try may be unbound in except. Move shared conversions just BEFORE try or preserve the original argument evaluation."
        )
    if lost_conversion(before, after):
        raise ValueError(
            "Pass equivalent arguments to callbacks. Reuse their converted values locally before dispatch."
        )
    if risky(before) != risky(after):
        raise ValueError("No new global or persistent caches")
    return "\n".join(
        l
        for l in difflib.unified_diff(before.splitlines(), after.splitlines(), n=0)
        if l[:1] in ("+", "-") and l[1:3] != "++" and l[1:3] != "--"
    )[:2100]


def align(before, first, last, code):
    """Keep the definition, decorators and docstring when a full replacement is supplied."""
    import textwrap

    choices = [
        n
        for n in ast.walk(ast.parse(before))
        if isinstance(n, ast.FunctionDef) and first == n.lineno and last == n.end_lineno
    ]
    if not choices:
        return first, last, code
    target = choices[0]

    def body_start(node):
        body = node.body
        if len(body) > 1 and ast.get_docstring(node, clean=False) is not None:
            body = body[1:]
        return body[0].lineno

    clean = textwrap.dedent(code)
    try:
        parsed = ast.parse(clean)
    except SyntaxError:
        return first, last, code
    if len(parsed.body) == 1 and isinstance(parsed.body[0], ast.FunctionDef):
        func = parsed.body[0]
        if (
            func.name != target.name
            or ast.dump(func.args) != ast.dump(target.args)
            or func.decorator_list
        ):
            raise ValueError("Keep the original signature and decorators")
        clean = textwrap.dedent("\n".join(clean.splitlines()[body_start(func) - 1 : func.end_lineno]))
    elif any(isinstance(n, (ast.FunctionDef, ast.ClassDef)) for n in parsed.body):
        return first, last, code
    start = body_start(target)
    if start <= first:
        return first, last, code
    return start, last, clean


def unsafe_retry(before, after):
    """Find new try-local values that the handler might read before assignment."""

    def risks(src):
        values = set()
        for n in ast.walk(ast.parse(src)):
            if not isinstance(n, ast.Try):
                continue
            defined = {
                v.id
                for s in n.body
                for v in ast.walk(s)
                if isinstance(v, ast.Name) and isinstance(v.ctx, ast.Store)
            }
            used = {
                v.id
                for handler in n.handlers
                for v in ast.walk(handler)
                if isinstance(v, ast.Name) and isinstance(v.ctx, ast.Load)
            }
            values.update(defined & used)
        return values

    return bool(risks(after) - risks(before))


def ranges(indexes):
    """Show closed interval boundaries as well as line numbers."""
    import itertools

    result = []
    for _, group in itertools.groupby(enumerate(sorted(indexes)), key=lambda pair: pair[1] - pair[0]):
        numbers = [i for _, i in group]
        result.append(f"{numbers[0]}-{numbers[-1]}")
    return ", ".join(result)


def restrict(tool, visible):
    """Give the executor a list of exactly the file paths it can use on this attempt."""
    import copy

    result = copy.deepcopy(tool)
    props = result["function"]["parameters"]["properties"]
    props["path"].update(enum=sorted(visible))
    valid = [i for numbers in visible.values() for i in numbers]
    for key in ("first", "last"):
        props[key].update(
            minimum=min(valid),
            maximum=max(valid),
            description="Inclusive line number from a single visible range in the chosen file.",
        )
    return result
