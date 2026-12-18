"""A measured edit loop. The improvement model specifies the order of search in policy.json."""

import ast
import json
import re
import subprocess
import textwrap
import time
from collections import defaultdict
from pathlib import Path

import review
import edits
import examples

HERE = Path(__file__).resolve().parent
POLICY = json.loads((HERE / "policy.json").read_text())
EDIT = {
    "type": "function",
    "function": {
        "name": "replace_lines",
        "description": "Replace one inclusive range of original numbered source lines with complete Python code.",
        "parameters": {
            "type": "object",
            "required": ["path", "first", "last", "idea", "invariant", "code"],
            "properties": {
                "path": {"type": "string"},
                "first": {"type": "integer"},
                "last": {"type": "integer"},
                "idea": {
                    "type": "string",
                    "description": "What repeated work does this remove? Name the operation briefly.",
                },
                "invariant": {
                    "type": "string",
                    "description": "One condition that makes the optimization valid on other inputs, and what happens if it is false.",
                },
                "code": {
                    "type": "string",
                    "description": "Raw replacement lines, WITH their original leading indentation. No line numbers. No fences.",
                },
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
        if p.returncode == 0 and args[0].endswith(("probe.py", "examples.py")):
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
        block = [f"\n{path}  {node.name}  (sampled line {hot}, visible ranges {edits.ranges(indexes)})"]
        emphasis = [str(i) for i in r.get("lines", []) if i in indexes]
        if emphasis:
            block.append("Expensive lines in decreasing order: " + ", ".join(emphasis))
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
        raise ValueError(
            "Both line numbers must occur in this snippet. Use the actual last numbered line, not one past its end."
        )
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
    args["first"], args["last"], stripped = edits.align(before, first, last, stripped)
    first, last = args["first"], args["last"]
    if not set(range(first, last + 1)).issubset(visible[path]):
        raise ValueError("The edit spans omitted lines. Use a smaller visible change within one block.")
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
    head = (
        f"Timed workload\n{task['workload']}\nProfile weights, larger is hotter. "
        "Entry means called directly from the workload. Only shown snippets are editable.\n"
    )
    reference_check = None
    seen_targets = defaultdict(int)
    events, best, tried = [], None, set()
    last_patch = ""
    schedule = list(POLICY["attempts"])
    repairs = 0
    # Try more independent edits only while the speedup is small.
    schedule.extend([{**s, "extension": True} for s in POLICY["attempts"][:4]])
    review_cache = {}
    tests_cache = {}
    for j, step in enumerate(schedule):
        if step.get("extension") and best and best[0] >= 1.6:
            break
        if remaining() < 115 or getattr(llm, "calls", 0) >= 36:
            break
        event = {"try": j + 1, "focus": step["focus"]}
        target_name = None
        file = None
        try:
            pool = [r for r in stats if seen_targets[(r["path"], r["line"])] < (2 if j < 4 else 1)]
            if not pool or step.get("repair"):
                pool = stats
            if step.get("extension"):
                # Look above hot leaves. A moderate-cost frame that repeatedly calls a helper
                # often offers a better algorithm than the innermost, already optimized helper.
                callers = {r["caller"] for r in stats if r.get("caller")}
                inner = [
                    r
                    for r in stats
                    if r["name"] in callers
                    and not r["entry"]
                    and seen_targets[(r["path"], r["line"])] < 2
                ]
                if len(inner) >= 2:
                    pool = inner
                elif len(pool) < 4:
                    pool = stats
            if not any(r["total"] > 0.12 * stats[0]["total"] for r in pool):
                pool = stats
            snippets, visible = context(
                repo, pool, step["focus"], budget=17000, target=step.get("repair_target")
            )
            if not snippets:
                snippets, visible = context(repo, stats, step["focus"])
            if not snippets:
                raise ValueError("No usable source")
            table = "\n".join(
                f"{r['name']} total {r['total']} self {r['self']} entry {r['entry']} "
                f"calls {r['calls'] or '?'} caller {r['caller']} {' '.join(r['args'])}"
                for r in pool[:40]
                if r["path"] in visible
                and (r["hot"] in visible[r["path"]] or r["line"] in visible[r["path"]])
                and not r["name"].startswith("<")
            )
            user = (
                head
                + table
                + f"\nOriginal source, line_number|code. Preserve indentation.\n{snippets}\n"
                f"Previous attempts and feedback on this problem\n{review.summary(events)}\n"
                + (f"Last edit, already undone:\n{last_patch}\n" if step.get("repair") else "")
                + f"{step['instruction']}\n"
                "Call replace_lines once with a SMALL contiguous body edit. Both boundary lines are REPLACED. "
                "If inserting before a line, include its original content again. Leave the function signature, "
                "decorators and globals alone. Preserve errors and return type. Avoid specialization to workload "
                "values, persistent caches and changes to the benchmark. Keep the generic fallback. "
                "Do not include line numbers or Markdown in code. Where the code calls a polymorphic dispatch "
                "method, do not replace the call with a fixed-format result. Ensure any new shortcut is justified "
                "by the general contract of the function. No skipped validation, precision loss or added side effects. "
                "A symbolic predicate can be true, false OR unknown. Do not replace a three-valued "
                "predicate by a Python boolean. Use the exact printed bounds. Prefer editing a few lines. "
                "A branch that simply skips a necessary operation will be rejected. "
                "Reuse already-converted arguments locally across exception retries. Keep callback types unchanged. "
                "Do not rebuild whole modules. Use only existing dependencies. Preserve bounds in loops "
                "and slices, starting indices and special cases. Use the original line numbers."
                + (
                    " New approach required. Re-examine the timed call from a different direction."
                    if step.get("extension")
                    else ""
                )
            )
            if step.get("repair"):
                user += (
                    "\nMANDATORY fix for the immediately preceding error: "
                    + str(events[-1].get("error", ""))[-460:]
                )
            elif j % 3 == 1:
                user += (
                    "\nFor recursive conversions, add a narrowly guarded branch avoiding re-conversion "
                    "of already-native scalar types. Reuse the existing finalization and all its equality, "
                    "zero and sign checks. For sequence algorithms, collect all terms before aggregating."
                )
            elif step.get("extension"):
                user += (
                    "\nDo not repeat earlier failed edits. Look for the first caller in which the number "
                    "of expensive operations can be reduced asymptotically. Calls on growing prefixes are "
                    "often quadratic. Prefer one batch to pairwise reductions when semantics permit it."
                )
            args = edits.propose(
                llm,
                POLICY["system"],
                user,
                edits.restrict(EDIT, visible),
                temperature=0.45 if j < 2 else (0.92 if step.get("extension") else 0.75),
            )
            event["idea"] = str(args.get("idea", ""))[:180]
            event["invariant"] = str(args.get("invariant", ""))[:180]
            if args.get("path") in visible:
                frame = [r for r in stats if r["path"] == args["path"] and r["line"] <= args["first"]]
                if frame:
                    event["frame"] = max(frame, key=lambda r: r["line"])["line"]
            file, before, after = edit(repo, visible, args)
            event["target"] = f"{args['path']}:{args['first']}-{args['last']}"
            funcs = [r for r in stats if r["path"] == args["path"] and r["line"] <= args["first"]]
            if funcs:
                target_name = max(funcs, key=lambda r: r["line"])["name"]
                seen_targets[(args["path"], max(funcs, key=lambda r: r["line"])["line"])] += 1
            last_patch = edits.check(before, after)
            target = review.location(before, args["first"], args["last"], after)
            if not target:
                raise ValueError("Do not cross function boundaries. Edit one body only.")
            if (file, after) in tried:
                raise ValueError("Repeated patch")
            tried.add((file, after))
            file.write_text(after)
            trial = probe(task, "measure", min(140, remaining()))
            if not trial.get("seconds"):
                event["error"] = trial.get("error", "timing failed")
                continue
            if reference.get("observed") and not trial.get("observed"):
                event["error"] = "The new return value could not be checked."
                continue
            if reference.get("fingerprint") and reference["fingerprint"] != trial.get("fingerprint"):
                if reference_check is None:
                    # A workload may generate random data independently of Python's random.seed.
                    file.write_text(before)
                    second = probe(task, "measure", min(140, remaining()))
                    file.write_text(after)
                    reference_check = second.get("fingerprint") == reference.get("fingerprint")
                if reference_check:
                    event["error"] = (
                        "Workload output changed. Preserve the return value and input behavior."
                    )
                    continue
                event["comparison"] = "nondeterministic reference"
            speedup = base / trial["seconds"]
            event["ratio"] = round(speedup, 3)
            if speedup < 1.085 or (best and speedup <= best[0]):
                event["outcome"] = "no clear incremental speedup"
                continue
            if speedup < 1.30 and remaining() > 150:
                # Repeat marginal gains in reverse order before spending on tests.
                second_trial = probe(task, "measure", min(105, remaining()))
                file.write_text(before)
                second_base = probe(task, "measure", min(105, remaining()))
                file.write_text(after)
                if not second_base.get("seconds") or not second_trial.get("seconds"):
                    event["error"] = "Cannot reproduce the timing on a second measurement."
                    continue
                again = second_base["seconds"] / second_trial["seconds"]
                event["confirmation"] = round(again, 3)
                speedup = (speedup * again) ** 0.5
                if speedup < 1.10 or (best and speedup <= best[0]):
                    event["outcome"] = "marginal timing did not reproduce"
                    continue
            ok, tail = invoke(
                task,
                ["bin/test", "--no-subprocess", "--no-colors", *task["test_files"]],
                min(260, remaining()),
            )
            if not ok:
                event.update(outcome="tests failed", error=tail.split("DeprecationWarning:")[0][-620:])
                continue
            # Require corroboration before accepting an optimization.
            correlated = reference.get("observed") and reference["fingerprint"] == trial.get(
                "fingerprint"
            )
            verified = bool(correlated)
            # Test other arguments against the original behavior as well as the timed workload.
            if remaining() > 95:
                key = (args["path"], target["function"])
                calls = review_cache.get(key, [])
                if not calls:
                    calls = examples.propose(llm, args["path"], last_patch, task["workload"], target)
                check = examples.compare(task, invoke, file, before, after, calls, target)
                if check.get("tested", 0) < 2 and "mismatch" not in check and remaining() > 90:
                    extra = examples.propose(
                        llm, args["path"], last_patch, task["workload"], target, calls
                    )
                    calls = list(dict.fromkeys(calls + extra))
                    check = examples.compare(task, invoke, file, before, after, calls, target)
                review_cache[key] = calls
                event["extra_checks"] = check.get("tested", 0)
                event["extra_attempted"] = len(check.get("calls", calls))
                verified = verified or check.get("tested", 0) >= 2
                if "mismatch" in check:
                    event["error"] = (
                        f"Behavior regression on {check['mismatch']}: expected {check['original']}, got {check['patched']}"
                    )
                    continue
                if remaining() > 110:
                    outcome = review.adjacent(task, invoke, file, before, after, tests_cache)
                    event["neighbor"] = outcome["status"]
                    verified = verified or outcome["status"] == "passed"
                    if outcome.get("failure"):
                        event["error"] = (
                            "Unmodified code passes adjacent tests. Patch fails: " + outcome["failure"]
                        )
                        continue
            if event.get("comparison") == "nondeterministic reference" and not event.get(
                "extra_checks"
            ):
                event["error"] = (
                    "Need at least one matching input that reaches this edit on a random workload."
                )
                continue
            if not verified:
                event["error"] = (
                    "No independent check reached the edited code. Choose an observable change."
                )
                continue
            if remaining() > 65:
                finding = review.review_edit(llm, target, last_patch)
                if finding:
                    event["error"] = "Potential behavior change from independent review: " + finding
                    continue
            event["output_match"] = bool(correlated)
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
                and repairs < 3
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
                        "repair": True,
                        "repair_target": target_name,
                        "instruction": "Fix the exact error from the previous patch. Keep its optimization. The original code has been restored.",
                    },
                )
                repairs += 1
            if "frame" in event and "target" not in event:
                seen_targets[(args["path"], event["frame"])] += 1
            events.append(event)
    if best:
        best[1].write_text(best[2])
    return {
        "events": events,
        "output_check": bool(best and events[best[3] - 1].get("output_match")),
        "base": base,
        "selected": best[3] if best else None,
    }
