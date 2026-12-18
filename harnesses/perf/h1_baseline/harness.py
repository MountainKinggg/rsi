"""Human-written baseline for the code-speed benchmark: a plain shell-tool loop (mini-swe-agent style)."""
import json
import subprocess

SYSTEM = """You are a performance engineer. You are in a checkout of a Python library. Make the given workload
script run faster by editing the library source code. Do not edit tests or the workload. The unit tests must keep passing.
Use the bash tool to read code, profile, edit files and run things. When you are done, call finish."""

TOOLS = [
    {"type": "function", "function": {
        "name": "bash", "description": "Run a shell command in the repository root. Output is cut to 4000 characters.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "finish", "description": "End the task. The current state of the repository is graded.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}},
]


def bash(repo, python, command, seconds=180):
    env = {"PATH": f"{python.rsplit('/', 1)[0]}:/usr/bin:/bin", "HOME": repo, "TMPDIR": repo + "/..",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"}
    try:
        p = subprocess.run(["/bin/sh", "-c", command], cwd=repo, env=env, capture_output=True, text=True, timeout=seconds)
        out = (p.stdout + p.stderr).strip() or "(no output)"
        out = f"[exit {p.returncode}]\n" + out
    except subprocess.TimeoutExpired:
        out = f"[timed out after {seconds}s]"
    return out if len(out) <= 4000 else out[:2000] + "\n...[cut]...\n" + out[-2000:]


def solve(task, llm):
    repo, python = task["repo_dir"], task["python"]
    user = (f"Workload to speed up (saved as workload.py; run it with `python workload.py`):\n```python\n{task['workload']}\n```\n"
            f"Tests that must keep passing: `{task['test_command']}`")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    for _ in range(30):
        try:
            msg = llm.chat(messages, tools=TOOLS)
        except Exception:
            break
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls or None})
        if not calls:
            messages.append({"role": "user", "content": "Use the bash tool, or call finish."})
            continue
        for c in calls:
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            if c["function"]["name"] == "finish":
                return {"summary": args.get("summary", "")}
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": bash(repo, python, args.get("command", "true"))})
    return {"summary": "step limit"}
