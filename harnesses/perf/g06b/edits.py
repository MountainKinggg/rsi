"""Request a constrained body edit and reject changes to the surrounding module or API."""

import ast
import difflib
import json


def propose(llm, system, prompt, tool, explore, temperature):
    """Free choice on a few high-value attempts, bounded structured output otherwise."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    if explore:
        msg = llm.chat(messages, tools=[tool], temperature=temperature, max_tokens=4600)
        try:
            return json.loads(msg["tool_calls"][0]["function"]["arguments"])
        except (KeyError, IndexError, TypeError, ValueError):
            messages[-1]["content"] += "\nThe free turn ran out. Use a concise body edit now."
    msg = llm.chat(
        messages,
        tools=[tool],
        temperature=temperature,
        max_tokens=3700,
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

    if risky(before) != risky(after):
        raise ValueError("No new global or persistent caches")
    return "\n".join(
        l
        for l in difflib.unified_diff(before.splitlines(), after.splitlines(), n=0)
        if l[:1] in ("+", "-") and l[1:3] != "++" and l[1:3] != "--"
    )[:820]
