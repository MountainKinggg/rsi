"""Command line: evaluate a harness, run the improvement loop, print reports."""

import argparse
import json
import re
import time
from pathlib import Path

from . import llm, runner
from .paths import RUNS, ROOT


def get_bench(name):
    if name == "bird":
        from .bench_bird import Bird

        return Bird()
    if name == "perf":
        from .bench_perf import Perf

        return Perf()
    raise SystemExit(f"unknown benchmark {name}")


def cmd_eval(a):
    bench = get_bench(a.bench)
    tasks = bench.tasks(a.split, a.limit)
    name = a.name or f"{a.bench}-{Path(a.harness).name}-{a.split}-{time.strftime('%m%d-%H%M%S')}"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid run name")
    s = runner.run_eval(bench, (ROOT / a.harness).resolve(), tasks, RUNS / name, workers=a.workers)
    s.pop("passed")
    print(json.dumps(s, indent=1))


def cmd_cost(a):
    from .report import cost_table

    print(cost_table())


def cmd_replay(a):
    from .snapshot import compile_snapshot, show

    data = compile_snapshot()
    if a.json:
        print(json.dumps(data, indent=2))
    else:
        show(data)


def cmd_report(a):
    from .report import write_report

    write_report()


def cmd_demo(a):
    from .demo import main as demo, review_demo

    if a.review:
        review_demo()
    else:
        demo()


def main():
    p = argparse.ArgumentParser(prog="rsi")
    sub = p.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo", help="offline SQLite demonstration and replay of a real rejection")
    demo.add_argument(
        "--review",
        action="store_true",
        help="only the offline two-stage SQL review with a small SQLite database",
    )
    demo.set_defaults(fn=cmd_demo)
    replay = sub.add_parser("replay", help="recompute the recorded results offline without API calls")
    replay.add_argument("--json", action="store_true")
    replay.set_defaults(fn=cmd_replay)
    e = sub.add_parser("eval", help="run one harness on one split")
    e.add_argument("--bench", required=True)
    e.add_argument("--harness", required=True)
    e.add_argument("--split", default="dev")
    e.add_argument("--limit", type=int)
    e.add_argument("--name")
    e.add_argument("--workers", type=int, default=12)
    e.set_defaults(fn=cmd_eval)
    c = sub.add_parser("cost", help="spend so far, by role")
    c.set_defaults(fn=cmd_cost)
    r = sub.add_parser("report", help="write RESULTS.md from the recorded runs")
    r.set_defaults(fn=cmd_report)
    t = sub.add_parser("test", help="robustness checks (no model calls)")

    def tests(args):
        import unittest

        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
        raise SystemExit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)

    t.set_defaults(fn=tests)
    from .inspect_round import add_parser as add_inspect

    add_inspect(sub)
    from .final import add_parser as add_final
    from .improve import add_parser as add_improve

    add_improve(sub)
    from .search import add_parser as add_search

    add_search(sub)
    add_final(sub)
    a = p.parse_args()
    try:
        a.fn(a)
    except (llm.ConfigurationError, llm.BudgetExceeded) as exc:
        p.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
