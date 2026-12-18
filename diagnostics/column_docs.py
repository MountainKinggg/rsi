"""Audit the actual column descriptions supplied to the frozen SQL model.

The archive retains only hashes/counts of the documentation blocks and the
actions. A local dataset is sufficient to rebuild the documentation counts.
"""

import argparse
import hashlib
import importlib.util
import json
import re
from collections import Counter

from core.bench_bird import Bird
from core.evidence import records
from core.final import verify_frozen
from core.paths import HARNESSES, ROOT, RUNS
from core.runner import atomic_json

OUTPUT = ROOT / "provenance" / "column_docs.json"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def compile_docs(check_original=False):
    folder = HARNESSES / "bird" / "final"
    verify_frozen(folder)
    spec = importlib.util.spec_from_file_location("docstrings", folder / "harness.py")
    solver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(solver)
    b = Bird()
    result = {}
    for split in b.heldout:
        for tid in b.splits[split]:
            db = b.group(tid)
            if db in result:
                continue
            text = solver.column_docs(b.task_input({"id": tid}, None)["description_dir"])
            stats = Counter()
            for line in text.splitlines():
                name, sep, desc = line.partition(": ")
                if not sep or not name.startswith("  "):
                    continue
                stats["listed"] += 1
                if desc.endswith("(no description)"):
                    stats["blank"] += 1
                elif re.fullmatch(r"\([^)]+\)", desc):
                    stats["type_only"] += 1
                else:
                    stats["more_than_type"] += 1
            result[db] = dict(
                split=split, sha256=digest(text), characters=len(text), counts=dict(stats)
            )
        for k in (1, 2, 3):
            run = f"bird-final-{split}-r{k}"
            for tid, row in records(run).items():
                db = b.group(tid)
                path = RUNS / run / "traj" / f"{tid}.jsonl"
                line = path.read_text().splitlines()[-row["calls"]]
                data = json.loads(line)
                if check_original:
                    user = next(m["content"] for m in data["new_messages"] if m["role"] == "user")
                    docs = user.partition("\n\nColumn meanings (what each column contains):\n")[
                        2
                    ].partition("\n\nQuestion: ")[0]
                    hashed = digest(docs)
                else:
                    hashed = data.get("column_docs_sha256")
                    if not hashed:
                        user = next(m["content"] for m in data["new_messages"] if m["role"] == "user")
                        hashed = digest(
                            user.partition("\n\nColumn meanings (what each column contains):\n")[
                                2
                            ].partition("\n\nQuestion: ")[0]
                        )
                if hashed != result[db]["sha256"]:
                    raise ValueError(f"Documentation block differs in {run}/{tid}")
                result[db]["verified_attempts"] = result[db].get("verified_attempts", 0) + 1
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", action="store_true", help="Require full raw prompt records")
    parser.add_argument("--save", action="store_true", help="Write counts and hashes to provenance")
    args = parser.parse_args()
    output = compile_docs(args.original)
    if args.save:
        atomic_json(OUTPUT, output)
    elif output != json.loads(OUTPUT.read_text()):
        raise ValueError("Counts or documentation changed")
    for key, row in output.items():
        print(key, row["verified_attempts"], row["counts"])
