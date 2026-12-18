# A self-improving harness for Qwen

**SQL execution accuracy on three reserved databases rose from 62.33% to 69.33% after review.** Across three repetitions of 100 questions the reviewer fixed 23 initial answers and lost two. The estimated gain was 7.00 percentage points, with a paired 95% interval of 3.33 to 11.00 points. The original public result was already known before this follow-up. The evaluator's private test set was unavailable.

| Public split | Tasks | Human baseline | First freeze | With review | Review effect |
|---|---:|---:|---:|---:|---:|
| SQL on reserved databases | 100 | 61.67% | 62.33% | **69.33%** | +7.00 pp |
| SQL on familiar databases | 150 | 45.11% | 62.67% | **66.00%** | +3.33 pp |
| All SQL | 250 | 51.73% | 62.53% | **67.33%** | +4.80 pp |

The first comparison used independent runs. The follow-up reused only observable first-stage actions, executed the queries again in SQLite, verified the initial answer and made 996 new Qwen requests. Full estimated SQL cost per answer rose from USD 0.00616 to USD 0.00732. The 750 reviewed attempts added USD 0.8679 in charges.

On seven reserved **SymPy workloads**, the local SWE-efficiency score rose from **0.0000 to 0.3277**. The paired 95% interval for the gain was 0.1623 to 0.4893. Fourteen of 21 attempts earned credit. Three workloads earned credit in every run. Extra inputs revealed errors in three of the positive edits. Giving each zero credit, while retaining all 21 attempts, yields **0.2252** with a paired interval of 0.0828 to 0.3590. These post-freeze checks leave the original benchmark score unchanged.

Total recorded API charges were **USD 37.5033** of the USD 38 budget. Development cost USD 26.9702. Evaluation cost USD 10.5331, including the baseline, both freezes, incomplete requests and the separate live check. [RESULTS.md](RESULTS.md) contains task-level uncertainty, the cost ledger reconciliation and all three repeats.

Both models keep fixed weights. GLM-5.3 changes the prompts, tools or execution strategy around Qwen3.6-35B-A3B. The final solver can call Qwen and local tools. Only the development process can request GLM.

[English slides with speaker notes](slides.pptx) · [Slide PDF](slides.pdf) · [Code walkthrough](GUIDE.md) · [Machine-readable results](metrics.json)

## What the SQL checks establish

| Comparison on the three reserved databases | Original | Reviewed | Interpretation |
|---|---:|---:|---|
| Primary paired review | 187/300 | 208/300 | Same initial attempts, new review requests. The 95% interval for the gain is +3.33 to +11.00 points. |
| Also require a table read and matching row multiplicities | 178/300 | 200/300 | A stricter retrospective check leaves a 7.33-point advantage. |
| Nine-question subset of the primary study | 12/27 | 12/27 | Historical baseline on the same subset was 16/27. |
| Same nine questions with both stages run live | 12/27 | 14/27 | 209 fresh Qwen calls cost USD 0.1898. The interval for the gain includes zero. |

The nine questions came from a fixed hash of question IDs, three from each reserved database. Each was attempted three times. Sample selection was recorded while the main comparison was in progress. The fresh check verifies the deployment path. It uses the same public questions, and none of its 27 responses enters the primary score.

The reviewed solver missed 19 of 100 new-database questions every time. For 11 of these it returned the same wrong result three times. An offline simulation that stops at two identical results and otherwise requests a third estimates 71.33% accuracy, with a gain interval of −1.00 to +5.00 points. It would cost 2.32 times as much as a single reviewed attempt on this split. This calculation reuses the three draws and averages all six orderings. It was excluded from selection and from the frozen score.

## Start without credentials

Open a terminal in the extracted `rsi` directory. A Unix shell and Python 3.11 or newer are sufficient for the recorded walkthrough. The launcher tries Python 3.13, 3.12, 3.11 and then `python3`. Set `RSI_PYTHON` to select a specific interpreter.

```sh
./rsi replay
```

This command verifies task and split identities, frozen files, scores, action logs, recorded usage, later decisions and paired statistics. It reads the saved observations. It does not make model requests or measure code speed again.

```sh
./rsi demo --review
./rsi demo
./rsi inspect --bench bird --candidate g17
./rsi inspect --bench bird --candidate g02
./rsi inspect --bench perf --candidate g03d
./rsi cost
./rsi test
```

The short demo runs the exact frozen review code with three scripted model replies and real SQLite queries. It shows how counting each loan instead of each book changes an average. The longer demo also includes a failed SQL submission, training examples, a rejected change and the controlled last-turn study. `inspect` shows the proposal, measurements, decisions and exact source locations. Add `--diff` to print the source changes. Tests run with no external requests. The sandbox tests require macOS and skip when that facility is unavailable.

Reproduce the supplementary analyses from the recorded actions and observations with no network or additional data.

```sh
python3.13 -m diagnostics.last_turn
python3.13 -m diagnostics.live_check
python3.13 -m diagnostics.sql_fidelity
python3.13 -m diagnostics.agreement
```

To validate an unmodified download, run `shasum -a 256 -c SHA256SUMS` before rewriting reports. To regenerate the report, metrics and standalone HTML, run `./rsi report && python3.13 make_explain.py`. Python 3.11+ also works for the generator. The report uses the locked evaluation rather than any new replay directory.

## Run fresh inference

Use a macOS checkout under the home directory. Live task execution needs `sandbox-exec` and loopback networking. Setup also needs Git, curl, unzip, uv, network access, adequate space for the public databases and 23 detached SymPy worktrees. The sandbox fails closed on platforms without the required tool. Do not disable it to execute model-written code.

1. Run `./setup_data.sh all` once. For one benchmark, use `bird` or `perf`. The script makes no model calls. The SQL inputs come from BIRD mini-dev and the public database archive. Database journal mode is normalized before checking the file digests. The performance setup checks out recorded commits and installs the pinned task dependencies. It uses saved reference timings and does not reselect tasks based on current hardware.
2. Set `RSI_API_KEY` for the process or copy `.env.example` to `.env` and fill in the empty value. Keep the key outside any submitted files. This project used OpenRouter. The example endpoint in the project brief was different. The route, model names and provider preferences used for this experiment are in `config.json`. `RSI_BASE_URL` overrides the endpoint only. Use matching credentials, model identifiers, tool support and billing fields when changing providers. Other endpoints were not validated.
3. Check the input files with `python3.13 -m core.prepare_locked all --check`. Run both final comparisons with one command.

```sh
./rsi final --bench all --fresh
```

This is a paid operation. The runner verifies the frozen hashes and runs three repeats of the baseline, original SQL solver (`final` from g02), reviewed SQL solver (`final2` from g17) and frozen code solver (`final` from g04) on their respective splits. The live reviewed solver generates its own first answer. No recorded answer is available to it. Use `--sql-version review` to compare the SQL baseline and reviewed solver alone, or `--sql-version original` for the initial comparison. The default is `--sql-version all`.

Results go under `replays/<label>/`. The command prints the label. Continue an interrupted run with `./rsi final --bench all --resume LABEL` and the same SQL version option. Without `--fresh` or `--resume`, `final` uses existing runs and evaluates any missing ones. Use `replay` for strictly offline work. Sampling, API routing, concurrent load and elapsed time can all change live results.

The supplied `config.json` sets a USD 38 cumulative limit for new calls. Set `RSI_SPEND_LIMIT` lower to restrict a session. The client reserves a conservative amount before each call, coordinates concurrent processes and records provider charges in `runs/ledger.jsonl`. The packaged historical charges live separately in `provenance/ledger.jsonl`. The limit is a local estimate and cannot account for billing changes or requests made outside the client. Stop or resume explicitly when a project budget is exhausted. Completed tasks are checkpointed and a missing run summary cannot promote a candidate.

### Regrade saved answers without inference

After setup, the first two commands re-execute the original and follow-up SQL respectively. The performance audit applies saved diffs to freshly copied trees and repeats the workload and covering tests. The remaining diagnostics inspect column descriptions, behavior on extra inputs and the treatment of duplicate rows. Use a new output path when saving a fresh check.

```sh
./rsi audit --bench bird --workers 2
python3.13 -m diagnostics.transfer audit --workers 2
./rsi audit --bench perf
python3.13 -m diagnostics.column_docs
python3.13 -m diagnostics.guard_replay
python3.13 -m diagnostics.holdout_checks
python3.13 -m diagnostics.behavior_checks
python3.13 -m diagnostics.symbolic_checks
python3.13 -m diagnostics.sql_fidelity --output sql-check.json
python3.13 -m diagnostics.agreement --output agreement-check.json
```

The offline last-turn command checks the plan, variants, prefix digests and scored trajectories. Its `--live` option continues missing study arms using the dataset and API. The live SQL check also has a `--live` option that resumes missing work while preserving the 27-attempt sample. When the receipt already exists, it verifies the archived observations. Use `final --fresh` for independent inference. Neither diagnostic influences selection.

### Why there are two SQL freezes

The first solver added column meanings and a verified submission. It gained 17.56 points on familiar databases but only 0.67 points on the three reserved databases. The follow-up targeted that gap. Its host samples up to 2,048 records in referenced tables, shows missing values, storage types, sample frequencies and prior query observations, then executes a proposed replacement and a diagnostic query when needed. Qwen can keep the original, choose the alternative or repair it. Query errors and malformed responses fall back to the first answer.

Four training databases guided the review policy. Four other development databases supported a two-pass comparison. The new reviewer moved from 145 to 161 correct attempts out of 250, a 6.4-point gain. The development rule selected it before any new holdout runs. The original 100 new-database and 150 familiar-database questions were used only after selection. This follow-up measures the effect of review on those same public questions. No model was reranked based on these outcomes.

The recorded SQL reviews used `./rsi search --bench bird --mode paired --rounds 1` with versioned policies and reviewer implementations. Each proposed policy uses training evidence. The paired search stops once a reviewer is promoted. `history/transfer-plan.json`, `history/transfer-pairing.json` and `history/transfer-frozen.json` document the selection, source pairing and second freeze. `diagnostics/transfer.py` verifies the receipt and supports resuming an incomplete measurement. The original solver remains available for audit.

## How the system improves

| Responsibility | Evidence and action | Implementation |
|---|---|---|
| Execute a task | Qwen acts on SQL results or a local profile. The host measures a submitted answer or a patch. | `core/runner.py`, `core/gateway.py`, `harnesses/*/final/`, `harnesses/bird/final2/` |
| Improve the solver | GLM sees training failures, prior lessons and allowed source. It edits a copy or emits a validated policy. | `core/agent.py`, `core/revise.py`, `core/policy.py`, `improver/prompts/` |
| Improve the experiment | The operator defines tools, evidence limits and scoring. The controller applies a pilot, a screen, repeat confirmation and a regression check. | `core/search.py`, `core/improve.py`, `core/evidence.py`, `history/design-v3.json` |

The full editor can inspect training trajectories, query allowed training data, edit source and run small trials. The structured path asks for a falsifiable prediction and a policy that fits an instrumented engine. The policy can change which frames to target and when to stop. Deterministic code compiles and measures proposed patches, restores the initial source after trials and retains a qualifying edit. Saved generations contain the exact engine and policy used at the time. A suffix marks a revision tried before a development decision. Later templates may differ from the deployed generation.

A human defined the initial baselines, revised the profiling and validation tools, investigated false positives and chose which training branches to pursue. GLM authored proposals and strategies. The changes affected several components together. The measured comparison cannot isolate GLM's contribution or assign the improvement to a single prompt. The automated two-round test in `tests/test_search.py` uses scripted replies with real SQLite and checks that the second change is rejected, the first remains active, and the next proposal receives the previous lesson.

### Continue development on a working copy

These commands make paid calls and create new history. Use a separate extracted copy if preserving a review artifact. The SQL and performance holdouts are for final measurement only.

```sh
./rsi search --bench perf --rounds 2 --workers 4
./rsi search --bench bird --mode edit --rounds 2 --workers 6
./rsi improve --bench bird --rounds 1 --workers 6
```

`search` trains or reuses the incumbent, generates a new policy or edit, evaluates a fixed training pilot, screens promising trials on development data and records the outcome. The same command can resume a pending policy trial with matching inputs. `improve` is the full tool-using editor. Every evaluation uses a sandboxed child process with a local gateway, resource limits and a separate scratch directory. Only the controller can see gold answers. The editor's training view is checked against split membership. The final executor does not receive the API key or development ledger.

The current rule first compares one candidate run to the parent evidence available at that time. A checkpoint preserves that comparison if later confirmation is interrupted. Confirmation requires two development repeats for SQL or three for performance. A score increase of at least 0.02 needs at least 90% positive draws in a paired task bootstrap. The efficiency route requires at least 30% lower API cost with a score loss no greater than 0.005. Either route is rejected if stable losses exceed half the stable fixes. A rejection keeps the previous best pointer. Create a separate snapshot after further work with `./rsi freeze --bench perf --name final2`. Existing frozen snapshots cannot be silently replaced.

## Scope of the evidence

- **SQL.** BIRD mini-dev contains 500 SQLite questions. The original split was 101 training, 149 development, 150 reserved questions on familiar databases and 100 on three entirely reserved databases. Execution accuracy compares sets of rows on the same database. Column order matters, duplicate multiplicity and row order do not. Two empty result sets can match. There is a 30-second query timeout and a 200,000-row limit for predictions. These local comparisons do not assess every possible semantic difference.
- **Code.** The local SWE-efficiency proxy covers one library. Of 39 SymPy candidates, 23 had runnable workloads and tests on both revisions, original time at least 0.5 ms and reference speedup at least 1.30×. Up to six covering files were used. The split is 8 training, 8 development and 7 reserved workloads. The grader copies edits to existing library Python files into a pristine checkout. At least 1.10× speedup and passing tests are required for a positive score. The score is `min(1, log(speedup) / log(reference speedup))`. It uses minimum observed time and a cap of 200 repeats with a six-second target after at least three repeats. Long individual calls may exceed that target. The reference ratio is a recorded calibration. A benchmark pass cannot guarantee identical behavior on all inputs.
- **Selection history.** SQL g02 was initially rejected and later accepted after the rule changed and additional repeats were collected. Both decisions are preserved. The later SQL train2/dev2 search reused earlier development data, including 50 formerly trained questions in dev2. A legacy operator note after freezing g02 mentioned aggregate public holdout results. Later SQL exploration cannot be treated as a fresh blind comparison. New prompts exclude those notes. The versioned rule applies from performance g02 and SQL g07. Earlier statistics recomputed under it are labeled retrospective.
- **Uncertainty.** Every final task was attempted three times per arm. Intervals use 10,000 paired task resamples, seed 2026, keeping repeats of each task together. Questions in one database may be correlated. See also the omit-one-database results and additional patch checks. The organizer's private evaluation was unavailable.

## Reproduction details

The measurement host was an Apple M4 Max with 14 logical CPUs and 36 GiB memory, macOS 27.2.1, Python 3.13.18, SQLite 3.54.1, Git 2.50.1 and uv 0.12.12. SymPy used Python 3.11.15 and the packages in `provenance/requirements-perf.txt`. Grading was local CPU work. Remote accelerator type, GPU hours and energy use were unavailable. For latency, the task record includes API waits, local tools, copying and grading.

| Path | Content |
|---|---|
| `splits/` | Public workload definitions, fixed partitions, database and source hashes, reference timings and training patches. No reference patches for reserved tasks. |
| `runs/` | Scored rows, summaries, available manifests, compact tool actions and usage. Archived unfinished attempts and discarded baselines are excluded from all score calculations. |
| `history/` | Proposals, lessons, measured decisions, protocol and controller state. The raw early cost estimates can include concurrent calls. The report reconciles by request tag. |
| `provenance/` | Grader replays, training checks, module tests, receipts, dependency versions, license and a sanitized ledger. |
| `diagnostics/` | Independent rechecks and the controlled last-turn comparison. These do not modify benchmark grades. |
| `guide/` and `make_explain.py` | Standalone Chinese walkthrough, charts, interactive examples and code excerpts. |
| `scripts/` | Archive builder and optional deck authoring source. The delivered PowerPoint file is ready to present. |

### Rebuilding presentation materials

The supplied PowerPoint and PDF work without the authoring environment. The separate HTML can be regenerated with Python alone. The optional deck source uses Node.js, `@oai/artifact-tool` and the presentation authoring helpers. Point `TOOLS_DIR` at the external helper directory containing `native_layout_slots.mjs`, `artifact_tool_utils.mjs` and the presentation validation scripts. Point `RUNTIME_PYTHON` at a Python interpreter with `openpyxl` and the validator dependencies installed. These authoring dependencies are separate from benchmark execution and are not bundled. Use a new output directory for each build.

```sh
node scripts/build-slides.mjs metrics.json deck-work
```

The presentation is written to `deck-work/deliverable/slides.pptx`. The supplied PDF was exported with LibreOffice. The archive builder runs with `python3.13 scripts/package.py ../submission.zip` and requires an unused output path.

The archive excludes keys, raw private model reasoning, unneeded assistant text, tool output, literal home paths, downloaded datasets and scratch trees. It retains the final queries, patches, grades, expenses and observable tool calls. Older experiments predate some of the checks in the current runner. Their task rows and aggregate sums are checked during replay, but missing historical manifests cannot be reconstructed. Input checksums and code identity protect against accidental drift. A local archive alone is not independent proof of provider execution.

