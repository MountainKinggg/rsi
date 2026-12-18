## Benchmark: make code faster (SWE-efficiency, sympy subset)
Each task gives a checkout of the sympy repository at some commit and a workload script. The harness
must change the library source so that the workload runs faster, without breaking the unit tests.
`solve(task, llm)` returns any dict; what is graded is the state of the files in `task["repo_dir"]`.

Scoring per task, between 0 and 1: `log(achieved speedup) / log(speedup of the expert's patch)`,
capped at 1. It is 0 if no library file changed, if the workload no longer runs, if any of the
covering test files fails, or if the speedup is below 1.1x. Changes to tests are discarded. Only the
library may change, not the workload.

`task` keys: `repo_dir` (writable copy of the repository; the working directory to use), `workload`
(text of the workload script; also saved as `workload.py` in the repo), `test_files` (test files that
must keep passing), `python` (interpreter to use), `test_command` (runs those tests from `repo_dir`).
The harness runs sandboxed: no network, subprocesses allowed, and writes are possible only inside the
scratch folder, which is the parent of `repo_dir` (so `/tmp` is NOT writable; the executor's shell
commands that write there fail). There is no `git` history in `repo_dir`.

`llm.chat(messages, tools=None, **params)` returns the assistant message dict (`content`,
`tool_calls`, `reasoning`). Budget per task: {max_calls} model calls, {max_tokens} tokens in total,
{task_seconds} seconds; `hlib.BudgetExceeded` is raised when the call or token budget is used up.

`explore(target, query)`: target is a training task id; query is `grep <regex>` (searches the sympy
sources of that task) or a file path such as `sympy/ntheory/generate.py:100-200`.
