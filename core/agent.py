"""The improver agent: GLM in a plain tool-calling loop (our own minimal harness for the improver).

Its tools only look at training-split evidence and only write inside the candidate harness folder.
"""

import ast
import json
import re

from . import llm, runner
from .paths import ROOT, RUNS
from .evidence import RULE

PROMPTS = ROOT / "improver" / "prompts"
MARGIN, CONFIDENCE = RULE["absolute_gain"], RULE["bootstrap_positive_share"]
MAX_STEPS = 60  # tool steps per round
RUN_BUDGET = 30  # training-task runs per round
CLIP = 6000  # characters of one tool result


def fill(text, **values):
    """Replace {name} placeholders for the given names only (prompt files contain other braces)."""
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def tool(name, desc, **props):
    req = [k for k, v in props.items() if not v.pop("optional", False)]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req},
        },
    }


S, I = {"type": "string"}, {"type": "integer"}
TOOLS = [
    tool("list_files", "List the files of the candidate harness."),
    tool("read_file", "Read a file of the candidate harness.", path=dict(S)),
    tool(
        "write_file",
        "Create or overwrite a file of the candidate harness.",
        path=dict(S),
        content=dict(S),
    ),
    tool(
        "edit_file",
        "Replace one exact, unique piece of text in a file of the candidate harness.",
        path=dict(S),
        old=dict(S),
        new=dict(S),
    ),
    tool(
        "list_results",
        "Training results of the current best harness: one line per task (id, group, outcome, calls).",
        only_failures={"type": "boolean", "optional": True},
    ),
    tool(
        "view_task",
        "Full detail of one training task under the current best harness: question, "
        "predicted and reference answer, first rows of both, error.",
        task_id=dict(I),
    ),
    tool(
        "view_trajectory",
        "What the executor did on one training task (messages, tool calls, tool results; long "
        "parts are cut). Default: under the current best harness. Pass `run` (a name returned by run_tasks) to see "
        "what it did under your candidate.",
        task_id=dict(I),
        run={"type": "string", "optional": True},
    ),
    tool(
        "explore",
        "Look at the task environment; see the benchmark description for `target` and `query`.",
        target=dict(S),
        query=dict(S),
    ),
    tool(
        "run_tasks",
        "Run the CANDIDATE harness on some training tasks (max 8 per call) and return outcome, cost and "
        "errors per task. Uses the round's run budget.",
        task_ids={"type": "array", "items": dict(I)},
    ),
    tool(
        "finish",
        "End the round and hand the candidate over for measurement on the hidden development set.",
        hypothesis=dict(S),
        change=dict(S),
        expected=dict(S),
    ),
]


class ImproverAgent:
    def __init__(self, loop, parent, cand, n):
        self.loop, self.bench, self.parent, self.cand, self.n = loop, loop.bench, parent, cand, n
        self.dir = loop.hdir(cand)
        self.train_ids = set(self.bench.splits[self.bench.train_split])
        _, self.recs = loop.run(parent, self.bench.train_split)
        self.runs_left, self.steps, self.trial = RUN_BUDGET, 0, 0
        self.log = loop.hist / "improver_logs"
        self.log.mkdir(exist_ok=True)
        self.log = self.log / f"round{n:02d}.jsonl"

    # ---------- the loop ----------
    def run(self):
        messages = [
            {"role": "system", "content": self.system_prompt()},
            {"role": "user", "content": self.round_prompt()},
        ]
        proposal, warned = None, False
        turns = 0
        while self.steps < MAX_STEPS and turns < MAX_STEPS and proposal is None:
            turns += 1
            if self.steps >= MAX_STEPS - 6 and not warned:
                warned = True
                messages.append(
                    {
                        "role": "user",
                        "content": "About 5 steps left. Finish your edits and call `finish`.",
                    }
                )
            try:
                msg, _ = llm.chat(
                    "improver",
                    {"messages": messages, "tools": TOOLS, "max_tokens": 32000},
                    tag=f"improve-{self.bench.name}-{self.n}",
                    timeout=600,
                )
            except (llm.BudgetExceeded, llm.ConfigurationError):
                raise
            except llm.LLMError as e:
                self.note({"error": str(e)})
                break
            calls = [
                c
                for c in (msg.get("tool_calls") or [])
                if isinstance(c, dict)
                and c.get("id")
                and isinstance(c.get("function"), dict)
                and isinstance(c["function"].get("name"), str)
                and isinstance(c["function"].get("arguments"), str)
            ]
            messages.append(
                {"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls or None}
            )
            self.note(
                {
                    "assistant": msg.get("content"),
                    "calls": [
                        (c["function"]["name"], c["function"]["arguments"][:3000]) for c in calls
                    ],
                }
            )
            if not calls:
                messages.append({"role": "user", "content": "Use a tool, or call `finish`."})
            for c in calls:
                self.steps += 1
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                    if name == "finish":
                        proposal = {k: args.get(k, "") for k in ("hypothesis", "change", "expected")}
                        out = "ok"
                    else:
                        out = getattr(self, "t_" + name)(**args)
                except (llm.BudgetExceeded, llm.ConfigurationError):
                    raise
                except Exception as e:  # bad arguments, unknown tool, tool failure: tell the model
                    out = f"TOOL ERROR: {type(e).__name__}: {e}"
                out = (
                    out
                    if len(out) <= CLIP
                    else out[:CLIP] + f"\n... [cut, {len(out)} characters in total]"
                )
                self.note({"tool": name, "result": out[:1500]})
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
        if (
            proposal is None
        ):  # out of steps: one last call that can only be `finish`, so the record has a hypothesis
            messages.append(
                {
                    "role": "user",
                    "content": "Out of steps. Call `finish` now and describe what you changed.",
                }
            )
            try:
                msg, _ = llm.chat(
                    "improver",
                    {
                        "messages": messages,
                        "tools": TOOLS,
                        "max_tokens": 8000,
                        "tool_choice": {"type": "function", "function": {"name": "finish"}},
                    },
                    tag=f"improve-{self.bench.name}-{self.n}",
                    timeout=600,
                )
                args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
                proposal = {k: args.get(k, "") for k in ("hypothesis", "change", "expected")}
                self.note({"forced_finish": proposal})
            except (llm.BudgetExceeded, llm.ConfigurationError):
                raise
            except Exception as e:
                self.note({"error": f"forced finish failed: {e}"})
        return proposal or {
            "hypothesis": "(the improver did not call finish)",
            "change": "(see changed files)",
            "expected": "",
        }

    def logged_proposal(self):
        """The proposal from this round's improver log, if the improver reached `finish`."""
        if not self.log.exists():
            return None
        for row in reversed([json.loads(l) for l in self.log.read_text().splitlines()]):
            if "forced_finish" in row:
                return row["forced_finish"]
            for name, args in row.get("calls") or []:
                if name == "finish":
                    try:
                        a = json.loads(args)
                        return {k: a.get(k, "") for k in ("hypothesis", "change", "expected")}
                    except json.JSONDecodeError:  # the log keeps only the first 3000 characters
                        return None
        return None

    def note(self, row):
        with self.log.open("a") as f:
            f.write(json.dumps(row) + "\n")

    # ---------- prompts ----------
    def system_prompt(self):
        brief = fill((PROMPTS / f"{self.bench.name}.md").read_text(), **self.bench.limits)
        return fill(
            (PROMPTS / "system.md").read_text(),
            executor_model=llm.config()["executor"]["model"],
            bench_brief=brief,
        )

    def round_prompt(self):
        s, recs = self.loop.run(self.parent, self.bench.train_split)
        dev_runs = max(1, self.loop.n_runs(self.parent))
        dev, _, _ = self.loop.dev(self.parent, dev_runs)
        why, grp = {}, {}
        for i, r in recs.items():
            k = (r.get("grade") or {}).get("why") or r["status"]
            why[k] = why.get(k, 0) + 1
            g = grp.setdefault(self.bench.group(i), [0, 0])
            g[0] += r["score"] >= 1
            g[1] += 1
        return fill(
            (PROMPTS / "round.md").read_text(),
            round=self.n,
            parent=self.parent,
            dev_score=f"{dev:.3f}",
            dev_runs=dev_runs,
            margin=MARGIN,
            confidence=CONFIDENCE,
            confirm_runs=RULE["confirm_runs"][self.bench.name],
            cost_ratio=RULE["cost_ratio_if_cheaper"],
            loss=RULE["max_score_loss_if_cheaper"],
            train_score=f"{s['score']:.3f}",
            train_pass=len(s["passed"]),
            train_n=s["n"],
            calls=s["calls_per_task"],
            ptok=s["prompt_tokens_per_task"],
            ctok=s["completion_tokens_per_task"],
            secs=s["wall_seconds_per_task"],
            cost=round(s["cost_usd"] / s["n"], 5),
            why_table="\n".join(f"- {k}: {v}" for k, v in sorted(why.items(), key=lambda x: -x[1])),
            db_table="\n".join(f"- {k}: {a}/{b} correct" for k, (a, b) in sorted(grp.items())),
            history=self.loop.history_text(),
            lessons=self.loop.lessons_text(),
            files=", ".join(self.files()),
            max_steps=MAX_STEPS,
            run_budget=RUN_BUDGET,
        )

    # ---------- tools ----------
    def files(self):
        return sorted(
            str(p.relative_to(self.dir))
            for p in self.dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )

    def path(self, rel):
        p = (self.dir / rel).resolve()
        if not p.is_relative_to(self.dir.resolve()):
            raise ValueError("path is outside the candidate harness")
        return p

    def t_list_files(self):
        return "\n".join(f"{f} ({(self.dir / f).stat().st_size} bytes)" for f in self.files())

    def t_read_file(self, path):
        return self.path(path).read_text()[:40000]

    def t_write_file(self, path, content):
        p = self.path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return f"wrote {path} ({len(content)} characters)" + self.syntax(p)

    def t_edit_file(self, path, old, new):
        p = self.path(path)
        text = p.read_text()
        if text.count(old) != 1:
            return f"ERROR: `old` occurs {text.count(old)} times in {path}; it must occur exactly once."
        p.write_text(text.replace(old, new))
        return f"edited {path}" + self.syntax(p)

    def syntax(self, p):
        if p.suffix != ".py":
            return ""
        try:
            ast.parse(p.read_text())
            return ""
        except SyntaxError as e:
            return f"\nSYNTAX ERROR in {p.name}, line {e.lineno}: {e.msg}"

    def t_list_results(self, only_failures=False):
        rows = []
        for i in sorted(self.recs):
            r = self.recs[i]
            if only_failures and r["score"] >= 1:
                continue
            rows.append(
                f"{i} | {self.bench.group(i)} | score {r['score']} | {(r.get('grade') or {}).get('why') or r['status']} | calls {r.get('calls')}"
            )
        return "\n".join(rows)

    def check_train(self, task_id):
        if task_id not in self.train_ids:
            raise ValueError(f"task {task_id} is not a training task")

    def t_view_task(self, task_id):
        self.check_train(task_id)
        return json.dumps(
            self.bench.failure_detail({"id": task_id}, self.recs[task_id]), indent=1, default=str
        )

    def t_view_trajectory(self, task_id, run=None):
        self.check_train(task_id)
        if run and not re.fullmatch(rf"{self.bench.name}-{self.cand}-trial\d+", run):
            raise ValueError("`run` must be a name returned by run_tasks in this round")
        p = (
            RUNS
            / (run or f"{self.bench.name}-{self.parent}-{self.bench.train_split}-r1")
            / "traj"
            / f"{task_id}.jsonl"
        )
        out = []
        for row in map(json.loads, p.open()):
            for m in row["new_messages"]:
                out.append(f"[{m['role']}] {str(m.get('content') or '')[:1200]}")
            a = row["response"]
            calls = [
                (c["function"]["name"], c["function"]["arguments"][:600])
                for c in a.get("tool_calls") or []
            ]
            out.append(
                f"[assistant] content: {(a.get('content') or '')[:600]!r}\n  tool calls: {calls}"
            )
        return "\n".join(out)

    def t_explore(self, target, query):
        return self.bench.explore(target, query, self.train_ids)

    def t_run_tasks(self, task_ids):
        task_ids = [i for i in dict.fromkeys(task_ids)][:8]
        for i in task_ids:
            self.check_train(i)
        if len(task_ids) > self.runs_left:
            return f"ERROR: only {self.runs_left} training-task runs left in this round."
        self.runs_left -= len(task_ids)
        self.trial += 1
        name = f"{self.bench.name}-{self.cand}-trial{self.trial}"
        if (RUNS / name).exists():
            raise FileExistsError(f"Refusing to overwrite {name}")
        runner.run_eval(
            self.bench, self.dir, [{"id": i} for i in task_ids], RUNS / name, workers=8, quiet=True
        )
        rows = []
        for r in map(json.loads, (RUNS / name / "results.jsonl").open()):
            before = "passed" if self.recs[r["id"]]["score"] >= 1 else "failed"
            g = r.get("grade") or {}
            rows.append(
                f"task {r['id']}: score {r['score']} (parent {before}, {self.recs[r['id']]['score']}) | {g.get('why') or r['status']} | "
                f"calls {r['calls']}, tokens {r['prompt_tokens']}+{r['completion_tokens']}, {r['wall_seconds']}s"
                + (
                    f"\n   error: {(g.get('error') or r.get('error') or '')[:600]}"
                    if r["score"] < 1
                    else ""
                )
                + (
                    f"\n   answer: {str(g.get('sql') or g.get('summary') or r.get('result'))[:500]}"
                    if r["score"] < 1
                    else ""
                )
            )
        return (
            "\n".join(rows)
            + f"\n({self.runs_left} runs left; trajectories: view_trajectory with run='{name}')"
        )

    # ---------- gate: cheap checks before spending a dev evaluation ----------
    def preflight(self):
        """Returns a problem description, or None if the candidate may be measured."""
        if not (self.dir / "harness.py").exists():
            return "harness.py is missing"
        for p in self.dir.rglob("*.py"):
            if err := self.syntax(p):
                return err.strip()
        text = "\n".join(
            p.read_text(errors="replace")
            for p in self.dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        for word in self.bench.forbidden_words():
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", text):
                return f"the harness mentions `{word}` (task-specific content is not allowed)"
        if re.search(
            r"question_id|instance_id|db_id",
            text.replace('task["db_id"]', "").replace("task['db_id']", ""),
        ):
            return "the harness refers to task ids or database ids"
        return None

    def gate(self):
        problem = self.preflight()
        if problem:
            return problem
        # smoke test: 6 training tasks must run without crash / harness error / timeout
        name = f"{self.bench.name}-{self.cand}-gate"
        if (RUNS / name).exists():
            raise FileExistsError(f"Refusing to overwrite {name}")
        s = runner.run_eval(
            self.bench,
            self.dir,
            self.bench.tasks(self.bench.train_split)[:: max(1, len(self.train_ids) // 6)][:6],
            RUNS / name,
            workers=6,
            quiet=True,
        )
        bad = {k: v for k, v in s["status"].items() if k not in ("ok",)}
        if sum(bad.values()) >= 2:
            first = next(
                r
                for r in map(json.loads, (RUNS / name / "results.jsonl").open())
                if r["status"] != "ok"
            )
            return f"smoke test: {bad}; first error: {(first.get('error') or '')[-400:]}"
        return None
