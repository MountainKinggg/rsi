## Benchmark: text-to-SQL (BIRD mini-dev, SQLite)
Each task gives a natural-language question, sometimes a short piece of `evidence`, and a SQLite
database. `solve(task, llm)` must return `{"sql": "<one SELECT query>"}`.

Scoring is execution accuracy: the query is executed and the *set of result rows* must equal the set
of rows of the reference query exactly. Consequences:
- Extra or missing columns, or columns in a different order, are wrong.
- Row order and duplicate rows do not matter.
- Values must match exactly (1 vs 1.0 are equal in Python, but 0.5 vs 50.0 or 'a' vs 'A' are not;
  a rounded value differs from an unrounded one).

`task` keys: `question_id`, `db_id`, `question`, `evidence`, `db_path` (read-only SQLite file),
`description_dir` (folder of CSV files describing the columns of each table; may be incomplete).

`llm.chat(messages, tools=None, **params)` returns the assistant message dict (`content`,
`tool_calls`, `reasoning`). Budget per task: {max_calls} model calls, {max_tokens} tokens in total,
{task_seconds} seconds; `hlib.BudgetExceeded` is raised when the call or token budget is used up.
Sampling parameters can be passed, for example `llm.chat(messages, tools=TOOLS, temperature=0)`.
The executor writes long hidden reasoning (about 25 tokens/s), so every call costs seconds.

The development set contains only databases that do NOT appear in the training tasks. A rule, example
or column name that belongs to one database cannot help there and can mislead; the current harness
contains some. Prefer mechanisms that find such facts in the given database at run time, and wording
that holds for any database.

`explore(target, query)`: target is the name of a training database, query is a read-only SQL query.
