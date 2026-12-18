"""Turn a short profile into distinct implementation options, then check patch scope."""

import ast
import difflib
import json

PLAN = {
    "type": "function",
    "function": {
        "name": "choose_targets",
        "description": "Record a ranked shortlist of four independent behavior-preserving optimizations.",
        "parameters": {
            "type": "object",
            "required": ["options"],
            "properties": {
                "options": {
                    "type": "array",
                    "minItems": 4,
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "function": {
                                "type": "string",
                                "description": "Exact profiled function name",
                            },
                            "change": {
                                "type": "string",
                                "description": "One specific, implementable algorithm or fast path.",
                            },
                            "invariant": {
                                "type": "string",
                                "description": "What must be preserved for other valid inputs.",
                            },
                        },
                        "required": ["function", "change", "invariant"],
                    },
                }
            },
        },
    },
}


def call_tool(llm, system, prompt, tool, limit, temp):
    msg = llm.chat(
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        tools=[tool],
        temperature=temp,
        max_tokens=limit,
        reasoning={"enabled": False},
        tool_choice={"type": "function", "function": {"name": tool["function"]["name"]}},
    )
    calls = msg.get("tool_calls") or []
    if not calls:
        raise ValueError("Missing tool response")
    return json.loads(calls[0]["function"]["arguments"])


def shortlist(llm, evidence, system):
    prompt = (
        "You are reviewing a performance profile. Use choose_targets to nominate FOUR distinct optimizations. "
        "Prioritize the actual timed operation. Look upstream of hot leaf functions for places to ELIMINATE many "
        "calls at once, using the mathematical structure, available library primitives, immutable inputs or a "
        "guarded common-case branch plus the unmodified fallback. Give precise pseudocode for the change. "
        "Use distinct targets when possible. Avoid mere local variable bindings, comments, persistent caches, "
        "skipped semantics and assumptions about this one input. No more than 60 words per option."
    )
    try:
        items = call_tool(llm, system, evidence + "\n" + prompt, PLAN, 1950, 0.48)["options"]
        return [
            x
            for x in items[:5]
            if isinstance(x, dict)
            and isinstance(x.get("function"), str)
            and isinstance(x.get("change"), str)
        ]
    except Exception:
        return []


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
