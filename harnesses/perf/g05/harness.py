"""A measured edit loop. The improvement model specifies the order of search in policy.json."""

import ast
import json
import re
import subprocess
import textwrap
import time
from collections import defaultdict
from pathlib import Path

import planner

HERE = Path(__file__).resolve().parent
POLICY = json.loads((HERE / "policy.json").read_text())
EDIT = {
    "type": "function",
    "function": {
        "name": "replace_lines",
        "description": "Replace one inclusive range of original numbered source lines with complete Python code.",
        "parameters": {
            "type": "object",
            "required": ["path", "first", "last", "code", "idea"],
            "properties": {
                "path": {"type": "string"},
                "first": {"type": "integer"},
                "last": {"type": "integer"},
                "code": {
                    "type": "string",
                    "description": "Raw replacement lines, WITH their original leading indentation. No line numbers. No fences.",
                },
                "idea": {"type": "string", "description": "One short sentence about this change."},
            },
        },
    },
}


def invoke(task, args, seconds):
    repo = task["repo_dir"]
    env = {
        "PATH": str(Path(task["python"]).parent) + ":/usr/bin:/bin",
        "HOME": repo,
        "TMPDIR": repo,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONWARNINGS": "ignore",
    }
    try:
        p = subprocess.run(
            [task["python"], *args],
            cwd=repo,
            env=env,
            timeout=max(1, seconds),
            capture_output=True,
            text=True,
            errors="replace",
        )
        if p.returncode == 0 and args[0].endswith("probe.py"):
            return True, p.stdout
        return p.returncode == 0, (p.stdout + p.stderr).replace(repo + "/", "")[-4000:]
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)[:240]


def probe(task, mode, seconds):
    ok, out = invoke(task, [str(HERE / "probe.py"), mode], seconds)
    if ok:
        for line in reversed(out.splitlines()):
            if line.startswith("@@PROBE@@"):
                return json.loads(line[9:])
    return {"error": out[-450:]}


def context(repo, stats, focus, budget=15300, target=None):
    """Show whole functions when possible, and a window around the hottest line otherwise."""

    def ordered(key):
        return sorted(stats, key=lambda s: (s[key], s["total"]), reverse=True)

    order = [focus, "self", "entry", "total"] if focus != "mixed" else ["total", "entry", "self"]
    order = list(dict.fromkeys(order))
    ranked = [r for batch in zip(*(ordered(k) for k in order)) for r in batch]
    if target:
        ranked.sort(key=lambda r: r["name"] != target)
    sources, seen, selected = {}, set(), defaultdict(set)
    chunks = []
    for r in ranked:
        path, line = r["path"], r["line"]
        if (
            (path, line) in seen
            or r["name"].startswith("<")
            or r["name"] in ("wrapper", "__getattribute__")
        ):
            continue
        seen.add((path, line))
        if path not in sources:
            src = (repo / path).read_text()
            nodes = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)]
            sources[path] = src.splitlines(), nodes
        lines, nodes = sources[path]
        matches = [
            n
            for n in nodes
            if n.name == r["name"]
            and min([n.lineno] + [x.lineno for x in n.decorator_list]) <= line <= n.end_lineno
        ]
        if not matches:
            continue
        node = min(matches, key=lambda n: n.end_lineno - n.lineno)
        start, end = node.lineno, node.end_lineno
        hot = max(start, min(end, r["hot"]))
        indexes = list(range(start, end + 1))
        if len(indexes) > 115 and node.name != target:
            indexes = sorted(
                set(indexes[:13] + list(range(max(start, hot - 47), min(end, hot + 53) + 1)))
            )
        if isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            doc = node.body[0]
            if doc.end_lineno - doc.lineno > 7:
                indexes = [i for i in indexes if i < doc.lineno + 2 or i > doc.end_lineno]
        indexes = [i for i in indexes if i not in selected[path]]
        if not indexes:
            continue
        block = [f"\n{path}  {node.name}  (lines {start}-{end}, sampled line {hot})"]
        if not selected[path]:
            imports = [line[:155] for line in lines if line.startswith(("from ", "import "))]
            if imports:
                block.append("Some module imports (not editable): " + "; ".join(imports)[:680])
        previous = indexes[0] - 1
        for i in indexes:
            if i != previous + 1:
                block.append("... omitted ...")
            block.append(f"{i}|{lines[i - 1]}")
            previous = i
        chunk = "\n".join(block)
        if len(chunk) > budget:
            continue
        budget -= len(chunk)
        selected[path].update(indexes)
        chunks.append(chunk)
        if budget < 850 or len(chunks) >= 7:
            break
    return "\n".join(chunks), selected


def edit(repo, visible, args):
    path, first, last, code = (args[k] for k in ("path", "first", "last", "code"))
    if path not in visible or first > last or first < 1 or last - first > 260 or not code.strip():
        raise ValueError("Use a shown file and an inclusive range of source lines")
    if first not in visible[path] or last not in visible[path]:
        raise ValueError("Both boundary lines must be visible in the current source")
    file = (repo / path).resolve()
    if (
        not file.is_relative_to(repo / "sympy")
        or "tests" in file.relative_to(repo).parts
        or file.suffix != ".py"
    ):
        raise ValueError("Only library source files are editable")
    before = file.read_text()
    lines = before.splitlines(True)
    if re.search(
        r"(?m)^\s*(?:from|import)\s+(?:os|sys|socket|shutil|subprocess|timeit|ctypes|pickle|pathlib)\b|\b(?:eval|exec|__import__|open)\s*\(",
        code,
    ):
        raise ValueError("Use a local algorithm change without IO or dynamic execution")
    stripped = code.strip("\n")
    if stripped.startswith("```"):
        stripped = "\n".join(stripped.splitlines()[1:-1])
    prefix = re.match(r"[ \t]*", lines[first - 1]).group()
    candidates = [stripped, textwrap.indent(textwrap.dedent(stripped), prefix)]
    if prefix and not stripped[0].isspace():
        candidates.reverse()
    for replacement in candidates:
        after = "".join(lines[: first - 1] + [replacement.rstrip() + "\n"] + lines[last:])
        if after == before:
            raise ValueError(
                "The replacement repeats the original source verbatim. Replace only the few hot lines with DIFFERENT code."
            )
        try:
            compile(after, str(file), "exec")
        except SyntaxError as e:
            error = f"Syntax error at {e.lineno}: {e.msg}"
            continue
        return file, before, after
    raise ValueError(error)


def solve(task, llm):
    """Old patches never survive a failed check. Only the best verified edit is installed."""
    start = time.monotonic()

    def remaining():
        return int(1350 - (time.monotonic() - start))

    repo = Path(task["repo_dir"]).resolve()
    prof = probe(task, "profile", 155)
    stats = prof.get("stats")
    if not stats:
        return {"events": [{"error": prof.get("error", "no library frames")}], "selected": None}
    reference = probe(task, "measure", 130)
    base = reference.get("seconds", prof["seconds"])
    table = "\n".join(
        f"{r['path']}:{r['line']} {r['name']}  total {r['total']}  self {r['self']}  "
        f"entry {r['entry']}  calls {r['calls'] or '?'}  caller {r['caller']}  {' '.join(r['args'])}"
        for r in stats[:16]
    )
    head = (
        f"Timed workload\n{task['workload']}\nProfile weights, larger is hotter. "
        f"Entry means called directly from the workload.\n{table}\n"
    )
    source, _ = context(repo, stats, "mixed", budget=19000)
    plans = planner.shortlist(llm, head + source, POLICY["system"])
    events, best, tried = [], None, set()
    last_patch = ""
    schedule = list(POLICY["attempts"])
    repairs = 0
    for j, step in enumerate(schedule):
        if remaining() < 115:
            break
        event = {"try": j + 1, "focus": step["focus"]}
        file = None
        try:
            plan = step.get("repair") or (plans.pop(0) if plans else {})
            snippets, visible = context(
                repo, stats, step["focus"], budget=17400, target=plan.get("function")
            )
            if not snippets:
                raise ValueError("No usable source")
            user = (
                head + f"Original source, line_number|code. Preserve indentation.\n{snippets}\n"
                f"Previous attempts and feedback on this problem\n{json.dumps(events)[-2000:]}\n"
                f"Previous edit, already undone:\n{last_patch}\n"
                f"{step['instruction']}\n"
                f"Here is a specific proposed approach. Implement it if it is valid and new: {json.dumps(plan)}\n"
                "Call replace_lines once with a SMALL contiguous body edit. Both boundary lines are REPLACED. "
                "If inserting before a line, include its original content again. Leave the function signature, "
                "decorators and globals alone. Preserve errors and return type. Avoid specialization to workload "
                "values, persistent caches and changes to the benchmark. Keep the generic fallback. "
                "Do not include line numbers or Markdown in code."
            )
            args = planner.call_tool(llm, POLICY["system"], user, EDIT, 4400, 0.48 if j < 3 else 0.68)
            event["idea"] = str(args.get("idea", ""))[:200]
            event["target"] = f"{args['path']}:{args['first']}-{args['last']}"
            file, before, after = edit(repo, visible, args)
            last_patch = planner.check(before, after)
            if (file, after) in tried:
                raise ValueError("Repeated patch")
            tried.add((file, after))
            file.write_text(after)
            trial = probe(task, "measure", min(140, remaining()))
            if not trial.get("seconds"):
                event["error"] = trial.get("error", "timing failed")
                continue
            if reference.get("fingerprint") and reference["fingerprint"] != trial.get("fingerprint"):
                event["error"] = (
                    "Workload output changed. Preserve the return value and input behavior."
                )
                continue
            speedup = base / trial["seconds"]
            event["ratio"] = round(speedup, 3)
            if speedup < 1.08 or (best and speedup <= best[0]):
                event["outcome"] = "no clear incremental speedup"
                continue
            ok, tail = invoke(
                task,
                ["bin/test", "--no-subprocess", "--no-colors", *task["test_files"]],
                min(260, remaining()),
            )
            if not ok:
                event.update(outcome="tests failed", error=tail[-650:])
                continue
            event["outcome"] = "tests passed"
            best = (speedup, file, after, j + 1)
            if speedup >= POLICY["stop_at"]:
                break
        except Exception as exc:
            event["error"] = f"{type(exc).__name__}: {exc}"[:360]
        finally:
            if file is not None:
                file.write_text(before)
            if (
                "error" in event
                and event.get("target")
                and repairs < 2
                and not step.get("repair")
                and not any(
                    t in str(event["error"])
                    for t in ("repeat", "Repeated", "No code", "state", "caches")
                )
            ):
                schedule.insert(
                    j + 1,
                    {
                        "focus": step["focus"],
                        "repair": plan or {"change": event.get("idea", "")},
                        "instruction": "Fix the exact error from the previous patch. Keep its optimization. The original code has been restored.",
                    },
                )
                repairs += 1
            events.append(event)
    if best:
        best[1].write_text(best[2])
    return {
        "events": events,
        "output_check": bool(reference.get("fingerprint")),
        "base": base,
        "selected": best[3] if best else None,
    }
