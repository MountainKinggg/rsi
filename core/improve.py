"""The outer loop: the improver model edits the executor's harness, the edit is measured, kept or undone.

One round = evidence -> hypothesis -> edit -> gate -> measure on hidden dev -> accept/reject -> lesson.
State lives in history/<bench>/ (state.json, experiments.jsonl, lessons.md), so a run can be resumed.
"""

import difflib
import json
import shutil
import time

from . import llm, runner
from .evidence import RULE, decision
from .agent import ImproverAgent, fill
from .paths import HARNESSES, HISTORY, RUNS, ROOT

PROMPTS = ROOT / "improver" / "prompts"


class Loop:
    def __init__(self, bench, workers=24, output=RUNS):
        self.output = output
        self.bench, self.workers = bench, workers
        self.hist = HISTORY / bench.name
        self.hist.mkdir(parents=True, exist_ok=True)
        self.state_path = self.hist / "state.json"
        self.state = (
            json.loads(self.state_path.read_text())
            if self.state_path.exists()
            else {"best": bench.baseline, "round": 0}
        )

    # ---------- measuring ----------
    def hdir(self, name):
        if not name or not name.replace("_", "").isalnum():
            raise ValueError("Invalid harness name")
        return HARNESSES / self.bench.name / name

    def run(self, harness, split, k=1):
        """Run (or load, if already done) evaluation number k of a harness on a split."""
        name = f"{self.bench.name}-{harness}-{split}-r{k}"
        if not (self.output / name / "summary.json").exists():
            print(f"[eval] {name}", flush=True)
            runner.run_eval(
                self.bench,
                self.hdir(harness),
                self.bench.tasks(split),
                self.output / name,
                self.workers,
            )
        manifest_path = self.output / name / "manifest.json"
        retained_pair = False
        if manifest_path.exists():
            saved = json.loads(manifest_path.read_text())
            expected_manifest = runner.manifest(self.bench, self.hdir(harness), self.bench.tasks(split))
            if (
                "shared_prefix" in saved
                and self.output == RUNS
                and self.bench.name == "bird"
                and split == "dev2"
                and harness.startswith("g")
            ):
                # A later editor may measure its new candidate live against a paired
                # incumbent. Rebuild the original provenance and compare the full record.
                from .prefix import SharedFirstStage

                retained_pair = True
                expected_manifest.update(SharedFirstStage.prefix_manifest(self.hdir(harness)))
            if saved != expected_manifest:
                raise ValueError(f"Refusing to reuse {name}: changed inputs or harness")
        summary = json.loads((self.output / name / "summary.json").read_text())
        rows = list(map(json.loads, (self.output / name / "results.jsonl").read_text().splitlines()))
        recs = {r["id"]: r for r in rows}
        if len(recs) != len(rows):
            raise ValueError(f"Duplicate task in {name}")
        expected = runner.summarize(list(recs.values()))
        if set(recs) != set(self.bench.splits[split]) or any(
            summary.get(k) != v for k, v in expected.items()
        ):
            raise ValueError(f"Run {name} is incomplete or its task IDs changed")
        if retained_pair:
            from .snapshot import checked

            checked(name, self.bench.splits[split])
        return summary, recs

    def n_runs(self, harness, split=None):
        split = split or self.bench.dev_split
        k = 0
        while (self.output / f"{self.bench.name}-{harness}-{split}-r{k + 1}" / "summary.json").exists():
            k += 1
        return k

    def dev(self, harness, runs):
        """Mean dev score and cost per task over the first `runs` evaluations."""
        ss = [self.run(harness, self.bench.dev_split, k)[0] for k in range(1, runs + 1)]
        return (
            sum(s["score"] for s in ss) / runs,
            sum(s["cost_usd"] / s["n"] for s in ss) / runs,
            [s["score"] for s in ss],
        )

    # ---------- one round ----------
    def round(self):
        st = self.state
        n, parent = st["round"] + 1, st["best"]
        cand = f"g{n:02d}"
        exp = {
            "round": n,
            "parent": parent,
            "candidate": cand,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

        print(f"\n===== round {n}: parent {parent} -> candidate {cand} =====", flush=True)

        # 1. evidence about the parent (train: visible to the improver; dev: score only)
        self.run(parent, self.bench.train_split)
        self.dev(parent, 1)

        # 2. the improver edits a copy of the parent
        if self.hdir(cand).exists() or any(self.output.glob(f"{self.bench.name}-{cand}-*")):
            raise FileExistsError(f"Existing experiment {cand} will not be overwritten")
        shutil.copytree(
            self.hdir(parent), self.hdir(cand), ignore=shutil.ignore_patterns("__pycache__")
        )
        agent = ImproverAgent(self, parent, cand, n)
        proposal = agent.run()
        exp.update(
            proposal=proposal, improver_steps=agent.steps, files_changed=self.diff_files(parent, cand)
        )

        # 3. gate, then measure, then decide
        if not exp["files_changed"]:
            decision, reason = "rejected", "the candidate is identical to its parent"
        elif problem := agent.gate():
            decision, reason = "rejected", "gate: " + problem
        else:
            decision, reason = self.decide(parent, cand, exp)

        exp.update(decision=decision, reason=reason)
        self.record(exp)
        return exp

    def decide(self, parent, cand, exp):
        """One screen, then paired confirmation with a prospectively specified regression guard."""
        split = self.bench.dev_split
        n = RULE["confirm_runs"][self.bench.name]

        def arm(harness, repeats):
            return [self.run(harness, split, k)[1] for k in range(1, repeats + 1)]

        # Record which parent repeats were available before the first decision. If the budget
        # runs out midway through confirmation, later parent runs cannot change this screen.
        from .final import tree_hash

        path = self.hist / "screens" / (cand + ".json")
        path.parent.mkdir(exist_ok=True)
        saved = json.loads(path.read_text()) if path.exists() else {}
        count = saved.get("parent_repeats", max(1, self.n_runs(parent)))
        p = arm(parent, count)
        c = arm(cand, 1)
        screened = decision(self.bench.name, p, c, screen=True)
        proof = {
            "parent": parent,
            "candidate": cand,
            "split": split,
            "parent_repeats": count,
            "parent_sha256": tree_hash(self.hdir(parent)),
            "candidate_sha256": tree_hash(self.hdir(cand)),
            "screen": screened,
        }
        if saved and saved != proof:
            raise ValueError("The saved first screen differs from its task records or harnesses")
        if not saved:
            runner.atomic_json(path, proof)
        exp.update(
            protocol="design-v3",
            development_split=split,
            screen=screened["reason"],
            screen_parent_repeats=count,
        )
        result = screened
        if result["decision"] == "confirm":
            result = decision(self.bench.name, arm(parent, max(n, len(p))), arm(cand, n))
        exp["measured"] = result["measured"]
        return result["decision"], result["reason"]

    def describe(self, parent, cand):
        """For a round where the improver ran out of steps before `finish`: describe the change from the diff."""
        diff = "".join(
            difflib.unified_diff(
                (self.hdir(parent) / "harness.py").read_text().splitlines(True),
                (self.hdir(cand) / "harness.py").read_text().splitlines(True),
            )
        )
        msg, _ = llm.chat(
            "improver",
            {
                "max_tokens": 4000,
                "messages": [
                    {
                        "role": "user",
                        "content": "Describe in two or three sentences what this change to an agent harness does.\n\n"
                        + diff[:30000],
                    }
                ],
            },
            tag=f"describe-{self.bench.name}-{cand}",
        )
        return {
            "hypothesis": "(reconstructed from the diff: the improver ran out of steps before `finish`)",
            "change": " ".join((msg.get("content") or "").split()),
            "expected": "",
        }

    def record(self, exp):
        # Refuse to overwrite the incumbent if another process has just committed a round.
        if self.state_path.exists() and json.loads(self.state_path.read_text()) != self.state:
            raise RuntimeError("The experiment state changed while this round was running")
        if any(e["round"] == exp["round"] for e in self.experiments()):
            raise ValueError("This round already has a decision")
        if exp["decision"] == "accepted":
            self.state["best"] = exp["candidate"]
            # Collect training evidence lazily if another improvement round starts.
        if "lesson" not in exp:
            exp["lesson"] = self.lesson(exp)
        from .accounting import candidate_spend

        exp["usd_this_round"] = round(candidate_spend(self.bench.name, exp["candidate"]), 6)
        self.state["round"] = max(self.state["round"], exp["round"])
        if (
            self.bench.name == "bird"
            and "final" not in self.state
            and (self.hdir("final") / "FROZEN.json").exists()
        ):
            self.state["final"] = "final"
        label = "re-judged, " if exp.get("rejudged") else ("resumed, " if exp.get("resumed") else "")
        with (self.hist / "experiments.jsonl").open("a") as f:
            f.write(json.dumps(exp) + "\n")
        with (self.hist / "lessons.md").open("a") as f:
            f.write(
                f"- **Round {exp['round']} ({exp['candidate']} from {exp['parent']}, {label}{exp['decision']})**: {exp['lesson']}\n"
            )
        runner.atomic_json(self.state_path, self.state)
        print(
            f"[round {exp['round']}] {label}{exp['decision']}: {exp['reason']}\n[lesson] {exp['lesson']}",
            flush=True,
        )

    def diff_files(self, a, b):
        fa = {
            p.relative_to(self.hdir(a)): p.read_bytes()
            for p in self.hdir(a).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        fb = {
            p.relative_to(self.hdir(b)): p.read_bytes()
            for p in self.hdir(b).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        return sorted(str(k) for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))

    def lesson(self, exp):
        p = exp.get("proposal") or {}
        text = fill(
            (PROMPTS / "lesson.md").read_text(),
            hypothesis=p.get("hypothesis"),
            change=p.get("change"),
            expected=p.get("expected"),
            measured=json.dumps(exp.get("measured"), indent=1),
            decision=exp["decision"],
            reason=exp["reason"],
        )
        try:
            msg, _ = llm.chat(
                "improver",
                {"messages": [{"role": "user", "content": text}], "max_tokens": 4000},
                tag=f"lesson-{self.bench.name}-{exp['round']}",
            )
            return " ".join((msg.get("content") or "").split()) or exp["reason"]
        except llm.LLMError:
            # The evaluation is complete. A missing reflection cannot invalidate the measured decision.
            return exp["reason"]

    # ---------- what the improver is told about the past ----------
    def experiments(self):
        p = self.hist / "experiments.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def history_text(self):
        p = self.hist / "experiments.jsonl"
        if not p.exists():
            return "(none yet)"
        out = []
        for e in map(json.loads, p.open()):
            pr, m = e.get("proposal") or {}, e.get("measured") or {}
            out.append(
                f"- Round {e['round']} {e['candidate']} (from {e['parent']}){' re-judged' if e.get('rejudged') else ''}: {e['decision'].upper()}. "
                f"Change: {pr.get('change')}. Result: {e['reason']}."
                + (
                    f" Cost/task ${m.get('candidate_cost_per_task')} vs ${m.get('parent_cost_per_task')}."
                    if m
                    else ""
                )
            )
        return "\n".join(out)

    def lessons_text(self):
        # Exclude free-form operator and presentation notes, which can mention the holdout.
        return (
            "\n".join(f"{e['candidate']}: {e['lesson']}" for e in self.experiments() if e.get("lesson"))
            or "(none yet)"
        )


def add_parser(sub):
    def cmd(a):
        from .cli import get_bench

        loop = Loop(get_bench(a.bench), workers=a.workers)
        budget = llm.config()["budget_usd"]
        for _ in range(a.rounds):
            if llm.spent_usd() >= budget:
                print(f"budget of ${budget} reached, stopping")
                break
            loop.round()
        print("best harness:", loop.state["best"])

    p = sub.add_parser("improve", help="run improvement rounds")
    p.add_argument("--bench", required=True)
    p.add_argument("--rounds", type=int, default=1)
    p.add_argument("--workers", type=int, default=24)
    p.set_defaults(fn=cmd)
