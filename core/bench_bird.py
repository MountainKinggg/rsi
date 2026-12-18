"""BIRD mini-dev (SQLite): question -> SQL, graded by execution accuracy (EX).

Reference SQL lives only in data/bird/gold/ and is read only here, in the
trusted process. The harness gets the question, the evidence and a read-only
database path.
"""

import json
import random
import sqlite3
import time

from .paths import CONFIG, DATA

BIRD = DATA / "bird"
GOLD = BIRD / "gold" / "mini_dev_sqlite.jsonl"
SPLITS = BIRD / "splits.json"
UNSEEN_DBS = [
    "european_football_2",
    "student_club",
    "toxicology",
]  # no question from these is ever shown to the improver


def db_path(db_id):
    return BIRD / "databases" / db_id / f"{db_id}.sqlite"


def execute(db_id, sql, seconds=30, max_rows=200000):
    """Run a query read-only with a time limit. Returns (rows, error)."""
    con = sqlite3.connect(f"file:{db_path(db_id)}?mode=ro", uri=True)
    deadline = time.time() + seconds
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(max_rows + 1)
        if len(rows) > max_rows:
            return None, f"more than {max_rows} rows"
        return rows, None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"[:300]
    finally:
        con.close()


def make_splits(seed=0):
    """train: improver sees everything. dev: improver sees only the score (used to accept/reject).
    test_seen / test_unseen: touched only for the final report."""
    rows = [json.loads(l) for l in GOLD.open()]
    rng = random.Random(seed)
    unseen = [r["question_id"] for r in rows if r["db_id"] in UNSEEN_DBS]
    by_db = {}
    for r in rows:
        if r["db_id"] not in UNSEEN_DBS:
            by_db.setdefault(r["db_id"], []).append(r["question_id"])
    s = {"train": [], "dev": [], "test_seen": [], "test_unseen": sorted(unseen)}
    for db in sorted(by_db):  # stratified by database: 25% / 37.5% / 37.5%
        ids = by_db[db]
        rng.shuffle(ids)
        a, b = round(len(ids) * 0.25), round(len(ids) * 0.625)
        s["train"] += ids[:a]
        s["dev"] += ids[a:b]
        s["test_seen"] += ids[b:]
    s = {k: sorted(v) for k, v in s.items()}
    SPLITS.write_text(json.dumps(s))
    return s


def make_splits2(seed=0, n_dev_dbs=4, max_train=100):
    """Phase 2: leave whole databases out of what the improver sees.

    dev2  = every former train/dev task of `n_dev_dbs` databases chosen with a fixed seed (score only).
    train2 = former train/dev tasks of the other databases (capped), fully visible to the improver.
    The two held-out test splits are not touched."""
    s = json.loads(SPLITS.read_text())
    rows = {r["question_id"]: r for r in map(json.loads, GOLD.read_text().splitlines())}
    pool = s["train"] + s["dev"]
    rng = random.Random(seed)
    dbs = sorted({rows[i]["db_id"] for i in pool})
    dev_dbs = sorted(rng.sample(dbs, n_dev_dbs))
    train = [i for i in pool if rows[i]["db_id"] not in dev_dbs]
    s["dev2"] = sorted(i for i in pool if rows[i]["db_id"] in dev_dbs)
    s["train2"] = sorted(rng.sample(train, min(max_train, len(train))))
    s["dev2_dbs"] = dev_dbs
    SPLITS.write_text(json.dumps(s))
    return s


class Bird:
    name = "bird"
    baseline = "h1_baseline"
    heldout = ["test_seen", "test_unseen"]
    # per task: wall-clock limit, model calls, total tokens, output tokens per call
    limits = {"task_seconds": 600, "max_calls": 16, "max_tokens": 250000, "max_output": 8000}

    def __init__(self):
        self.rows = {r["question_id"]: r for r in map(json.loads, GOLD.read_text().splitlines())}
        self.splits = json.loads(SPLITS.read_text()) if SPLITS.exists() else make_splits()
        # which splits the improvement loop uses: phase 1 was train/dev, phase 2 is train2/dev2 (config.json)
        self.train_split, self.dev_split = json.loads(CONFIG.read_text()).get(
            "bird_loop_splits", ["train", "dev"]
        )
        if self.dev_split not in self.splits:
            self.splits = make_splits2()
        self._gold = {}

    def tasks(self, split, limit=None):
        ids = self.splits[split] if isinstance(split, str) else split
        return [{"id": i} for i in ids[:limit]]

    def task_input(self, task, scratch):
        r = self.rows[task["id"]]
        return {
            "question_id": r["question_id"],
            "db_id": r["db_id"],
            "question": r["question"],
            "evidence": r["evidence"],
            "db_path": str(db_path(r["db_id"])),
            "description_dir": str(db_path(r["db_id"]).parent / "database_description"),
        }

    def read_paths(self, task):
        return [db_path(self.rows[task["id"]]["db_id"]).parent]

    def group(self, qid):
        return self.rows[qid]["db_id"]

    def forbidden_words(self):
        """Things a general harness has no reason to contain: database names."""
        return sorted({r["db_id"] for r in self.rows.values()})

    def explore(self, target, query, train_ids):
        """Improver tool: read-only query on a database that has training tasks."""
        if target not in {self.rows[i]["db_id"] for i in train_ids}:
            return "ERROR: not a training database. Available: " + ", ".join(
                sorted({self.rows[i]["db_id"] for i in train_ids})
            )
        rows, err = execute(target, query, seconds=20, max_rows=5000)
        return (
            err
            or "\n".join(" | ".join(str(v)[:100] for v in r) for r in rows[:40])
            + f"\n({len(rows)} rows)"
        )

    def gold_rows(self, qid):
        if qid not in self._gold:
            r = self.rows[qid]
            rows, error = execute(r["db_id"], r["SQL"], seconds=120)
            if error:
                raise RuntimeError(f"Reference execution failed for {qid}: {error}")
            self._gold[qid] = rows
        return self._gold[qid]

    def grade(self, task, result, scratch=None):
        """Official EX: the set of predicted rows equals the set of reference rows."""
        r = self.rows[task["id"]]
        sql = (result or {}).get("sql") if isinstance(result, dict) else None
        if not isinstance(sql, str) or not sql.strip():
            return {"score": 0.0, "bad_output": True, "why": "no_sql"}
        rows, err = execute(r["db_id"], sql)
        if err:
            return {"score": 0.0, "why": "exec_error", "error": err, "sql": sql}
        gold = self.gold_rows(task["id"])
        ok = set(rows) == set(gold)
        g = {"score": 1.0 if ok else 0.0, "sql": sql, "why": "correct" if ok else diff_kind(rows, gold)}
        if not ok:
            g["pred_shape"], g["gold_shape"] = shape(rows), shape(gold)
        return g

    def failure_detail(self, task, rec):
        """Full detail of one graded task, for the improver. Only ever called for train-split tasks."""
        r = self.rows[task["id"]]
        g = rec.get("grade") or {}
        d = {
            "question_id": r["question_id"],
            "db_id": r["db_id"],
            "question": r["question"],
            "evidence": r["evidence"],
            "status": rec["status"],
            "score": rec["score"],
            "why": g.get("why"),
            "predicted_sql": g.get("sql"),
            "reference_sql": r["SQL"],
            "error": g.get("error") or rec.get("error"),
        }
        if g.get("sql") and not g.get("error"):
            d["predicted_rows_head"] = [list(x) for x in (execute(r["db_id"], g["sql"])[0] or [])[:5]]
            d["predicted_shape"] = g.get("pred_shape")
        gold = self.gold_rows(task["id"])
        d["reference_rows_head"], d["reference_shape"] = [list(x) for x in gold[:5]], shape(gold)
        return d


def shape(rows):
    return [len(rows), len(rows[0]) if rows else 0]


def diff_kind(pred, gold):
    """Coarse label for a wrong answer, used to group failures."""
    if not pred:
        return "empty_result"
    if not gold:
        return "wrong_row_count"
    if len(pred[0]) != len(gold[0]):
        return "wrong_column_count"
    if len(set(pred)) != len(set(gold)):
        return "wrong_row_count"
    if sorted(map(repr, set(pred))) == sorted(map(repr, set(gold))):
        return "wrong_value"
    try:  # same values up to rounding / int-vs-float?
        close = all(
            len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
            for a, b in zip(sorted(set(pred), key=repr), sorted(set(gold), key=repr))
        )
    except Exception:
        close = False
    return "numeric_format" if close else "wrong_value"


def _close(x, y):
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return abs(x - y) <= 1e-2 * max(1.0, abs(y))
    return x == y
