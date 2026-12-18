"""Build a standalone Chinese interview walkthrough from the checked snapshot."""

import argparse
import json
import re
from pathlib import Path
from core.evidence import records
from core.paths import ROOT, RUNS
from core.snapshot import read, load_jsonl


def example():
    result = {}
    for h in ("h1_baseline", "g02"):
        name = f"bird-{h}-train-r1"
        rec = records(name)[79]
        steps = []
        for r in load_jsonl(RUNS / name / "traj/79.jsonl"):
            for c in r["response"].get("tool_calls") or []:
                fn = c["function"]
                args = json.loads(fn["arguments"])
                steps.append({"tool": fn["name"], "sql": args.get("query", args.get("sql", ""))})
        result[h] = {
            "score": rec["score"],
            "sql": rec["grade"]["sql"],
            "steps": steps,
            "calls": rec["calls"],
        }
    return result


def snippet(path, pattern, count):
    lines = (ROOT / path).read_text().splitlines()
    first = next(i for i, line in enumerate(lines) if re.search(pattern, line))
    return {"path": path, "start": first + 1, "text": "\n".join(lines[first : first + count])}


def build(data):
    perf = "harnesses/perf/" + data["perf"]["name"] + "/harness.py"
    data["capabilities"] = {
        k: (ROOT / perf).with_name(k + ".py").is_file()
        for k in ("examples", "review", "edits", "probe")
    }
    data["walkthrough"] = {
        "example": example(),
        "instances": {
            str(r["id"]): r["instance_id"] for r in read(ROOT / "splits/perf_instances.json")
        },
        "code": [
            snippet("core/runner.py", r"^def run_task", 31),
            snippet("core/agent.py", r"^    def check_train", 12),
            snippet("core/search.py", r"^def screen", 28),
            snippet("core/evidence.py", r"^def decision", 26),
            snippet("harnesses/bird/final/harness.py", r"if step == MAX_STEPS", 15),
            snippet(perf, r"^def solve", 25),
            snippet("core/final.py", r"^def verify_frozen", 9),
            snippet("core/prefix.py", r"^def verify_rows", 28),
            snippet("core/transfer.py", r"^def training_feedback", 22),
        ],
        "sample_patch": records("perf-g06-train-r1")[11]["grade"]["diff"],
    }
    if data.get("transfer"):
        folder = data["transfer"]["name"]
        data["walkthrough"]["code"].append(
            snippet(f"harnesses/bird/{folder}/harness.py", r"^def review", 60)
        )
        changes = []
        for i, run in ((172, 3), (167, 2), (493, 2)):
            before, after = [
                records(f"bird-{name}-test_unseen-r{run}")[i] for name in ("final", folder)
            ]
            if before["score"] == after["score"]:
                raise ValueError("The displayed reviewed query does not match its grade")
            changes.append(
                {
                    "id": i,
                    "run": run,
                    "original": before["result"]["sql"],
                    "revised": after["result"]["sql"],
                }
            )
        data["walkthrough"]["revisions"] = changes
        if "agreement" in data.get("audits", {}):
            draws = [
                [records(f"bird-{version}-test_unseen-r{k}") for k in (1, 2, 3)]
                for version in ("final", folder)
            ]
            library = {}
            for item in data["audits"]["agreement"]["questions"]:
                i = item["id"]
                library[i] = []
                for k, (a, b) in enumerate(zip(*draws, strict=True)):
                    if b[i]["score"] != item["scores"][k]:
                        raise ValueError("Walkthrough and reviewed grades disagree")
                    before, after = [v[i]["result"]["sql"] for v in (a, b)]
                    library[i].append(
                        {
                            "initial": before,
                            "changed": after if after != before else None,
                            "outcome": a[i]["grade"]["why"],
                        }
                    )
            data["walkthrough"]["queries"] = library
    clean_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    clean_json = clean_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (
        (ROOT / "guide/page.html")
        .read_text()
        .replace("<!--STYLE-->", (ROOT / "guide/style.css").read_text())
        .replace("<!--SCRIPT-->", (ROOT / "guide/render.js").read_text())
        .replace("<!--EVIDENCE-->", clean_json)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--metrics", type=Path, default=ROOT / "metrics.json")
    parser.add_argument("--out", type=Path, default=ROOT / "讲解.html")
    args = parser.parse_args()
    d = read(args.metrics)
    if d.get("preview") and args.out.resolve().is_relative_to(ROOT):
        raise SystemExit("Private layout previews must stay outside the submission")
    args.out.write_text(build(d))
    print(f"Wrote {args.out.name}")
