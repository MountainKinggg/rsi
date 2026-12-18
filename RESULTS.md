# Evaluation results

**After review, new-database accuracy was 69.33%** (208/300 attempts). This was +7.00 pp versus the original solver and +7.67 pp versus the baseline. The review fixed 23 attempts and lost 2. Across all 250 SQL questions, the reviewed solver reached 67.33%.

The original public results below were known before the follow-up. The follow-up version was selected on development data and frozen before rescoring. The initial SQLite actions were replayed and each review used new Qwen requests. [The paired follow-up](#frozen-follow-up-on-the-same-public-sql-questions) reports both comparisons separately.

The original frozen SQL harness answered 62.53% of questions correctly across three runs, up from 51.73%. The increase came mainly from new questions on familiar databases. That first comparison alone did not establish a gain on new databases.

The local performance score improved from 0.0000 to 0.3277 across seven reserved SymPy workloads. All estimates use public tasks. The evaluator's private holdout has never been available.

Extra behavioral checks found errors in 3 positively scored edits. Giving them zero credit lowers the performance mean to **0.2252**. All attempts remain in the denominator. [See the counterexamples](#resolving-the-matrix-comparisons).

## Holdout results

SQL uses execution accuracy, abbreviated EX. A percentage point is written as pp. Code uses a normalized continuous score. Each task appeared in all three paired evaluations. The combined SQL row weights each question equally.

| Split | Tasks | Baseline | Frozen | Change | Paired 95% interval |
|---|---:|---:|---:|---:|---:|
| Familiar databases | 150 | 45.11% | 62.67% | +17.56 pp | [+11.78, +23.33] pp |
| New databases | 100 | 61.67% | 62.33% | +0.67 pp | [-5.67, +7.00] pp |
| All SQL questions | 250 | 51.73% | 62.53% | +10.80 pp | [+6.40, +15.20] pp |
| SymPy performance | 7 | 0.0000 | 0.3277 | +0.3277 | [+0.1623, +0.4893] |

The intervals resample tasks 10,000 times with seed 2026 after averaging repeats within each task. They describe the sampled questions or workloads and ignore clustering within databases. Three databases and seven code tasks give limited evidence for transfer. SD below is the sample standard deviation of the three run means.

## What each run cost

Time, calls, token counts and API cost are averages per task. Time includes sandbox startup, model waits, tool execution and grading. Concurrent workers and provider latency varied. Wall time does not isolate solver speed.

| Split | Arm | Run 1 | Run 2 | Run 3 | SD | Calls | Input tokens | Output tokens | Seconds | USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Familiar databases | baseline | 47.33% | 45.33% | 42.67% | 2.34% | 7.39 | 17,618 | 2,542 | 42.8 | 0.00418 |
| Familiar databases | frozen | 62.67% | 64.00% | 61.33% | 1.33% | 7.76 | 34,344 | 3,285 | 37.4 | 0.00656 |
| New databases | baseline | 61.00% | 59.00% | 65.00% | 3.06% | 6.54 | 16,101 | 2,296 | 63.5 | 0.00379 |
| New databases | frozen | 63.00% | 63.00% | 61.00% | 1.15% | 7.00 | 29,935 | 2,714 | 30.2 | 0.00557 |
| All SQL questions | baseline | 52.80% | 50.80% | 51.60% | 1.01% | 7.05 | 17,011 | 2,444 | 51.1 | 0.00402 |
| All SQL questions | frozen | 62.80% | 63.60% | 61.20% | 1.22% | 7.46 | 32,581 | 3,057 | 34.5 | 0.00616 |
| SymPy performance | baseline | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 28.90 | 261,212 | 26,483 | 485.3 | 0.05128 |
| SymPy performance | frozen | 0.3893 | 0.4144 | 0.1793 | 0.1291 | 5.71 | 28,988 | 11,455 | 203.7 | 0.01378 |

SQL API cost per question changed by +53.2%. Performance API cost per task changed by -73.1%. Cost uses provider-reported USD. Model hosting hardware and electricity use were unavailable. The local grader used an Apple M4 Max with 14 logical CPUs and 36 GiB of memory. No local GPU job was used.

## Regressions and variability

For SQL, positive means correct. For performance, it includes partial credit. A stable fix moves from zero in all three baseline runs to positive in all three frozen runs. A stable loss reverses this. A flip means the same arm had both positive and zero outcomes across repeats.

| Split | First fixes | First losses | Stable fixes | Stable losses | Baseline flips | Frozen flips |
|---|---:|---:|---:|---:|---:|---:|
| Familiar databases | 36 | 13 | 8 | 0 | 65 | 54 |
| New databases | 13 | 11 | 0 | 1 | 31 | 22 |
| All SQL questions | 49 | 24 | 8 | 1 | 96 | 76 |
| SymPy performance | 5 | 0 | 3 | 0 | 0 | 3 |

## SQL transfer by database

| Database | Exposure | Questions | Baseline EX | Frozen EX | Change |
|---|---|---:|---:|---:|---:|
| california_schools | familiar | 18 | 29.63% | 53.70% | +24.07 pp |
| card_games | familiar | 26 | 55.13% | 73.08% | +17.95 pp |
| codebase_community | familiar | 12 | 22.22% | 47.22% | +25.00 pp |
| debit_card_specializing | familiar | 5 | 80.00% | 86.67% | +6.67 pp |
| financial | familiar | 17 | 39.22% | 60.78% | +21.57 pp |
| formula_1 | familiar | 21 | 50.79% | 57.14% | +6.35 pp |
| superhero | familiar | 19 | 31.58% | 47.37% | +15.79 pp |
| thrombosis_prediction | familiar | 32 | 56.25% | 75.00% | +18.75 pp |
| european_football_2 | new | 31 | 50.54% | 59.14% | +8.60 pp |
| student_club | new | 37 | 65.77% | 58.56% | -7.21 pp |
| toxicology | new | 32 | 67.71% | 69.79% | +2.08 pp |

The frozen SQL solver reduced wrong column counts by 54 on familiar databases across 450 attempts. On the 300 new-database attempts, 16 fewer wrong column counts coincided with 14 more wrong values and seven more wrong row counts. One error category per attempt describes the first detected difference. The counts do not identify a causal effect of any one prompt change.

| SQL outcome | Familiar baseline | Familiar frozen | New baseline | New frozen |
|---|---:|---:|---:|---:|
| correct | 203 | 282 | 185 | 187 |
| empty_result | 10 | 4 | 4 | 0 |
| exec_error | 3 | 0 | 3 | 0 |
| numeric_format | 12 | 12 | 14 | 14 |
| wrong_column_count | 71 | 17 | 23 | 7 |
| wrong_row_count | 32 | 31 | 30 | 37 |
| wrong_value | 119 | 104 | 41 | 55 |

### Sensitivity to one database

Remove each database in turn and recompute the gain across the remaining questions in the split. The documentation audit matches the block in each frozen request against a digest of the CSV-derived text. Text beyond a data type or an empty placeholder does not guarantee useful guidance.

| Database omitted | Remaining questions | Change without it | Entries beyond type | Frozen attempts checked |
|---|---:|---:|---:|---:|
| california_schools | 132 | +16.67 pp | 57/89 | 54 |
| card_games | 124 | +17.47 pp | 110/115 | 78 |
| codebase_community | 138 | +16.91 pp | 71/71 | 36 |
| debit_card_specializing | 145 | +17.93 pp | 13/21 | 15 |
| financial | 133 | +17.04 pp | 54/55 | 51 |
| formula_1 | 129 | +19.38 pp | 79/95 | 63 |
| superhero | 131 | +17.81 pp | 31/31 | 57 |
| thrombosis_prediction | 118 | +17.23 pp | 59/64 | 96 |
| european_football_2 | 69 | -2.90 pp | 103/199 | 93 |
| student_club | 63 | +5.29 pp | 48/48 | 111 |
| toxicology | 68 | +0.00 pp | 11/11 | 96 |

All eight familiar databases improved in the sample. Removing one leaves a gain between 16.67 and 19.38 points. Across the three new databases the corresponding range is −2.90 to +5.29 points. The uncertainty interval for each individual new database includes zero.

On student club, correct answers fell from 73 to 65 of 111, while wrong values rose from 18 to 27. All 48 listed column entries had documentation beyond type information. Question 306 illustrates an aggregation error. Two frozen runs summed distinct monetary values and one counted repeated budget lines. The question needs one entry per member and budget identifier before summing. This inspection took place after freezing and had no role in solver selection.

### Where the final SQL came from

An answer counts as submitted if its SQL matches a submit action after trimming whitespace and a final semicolon. The last-turn limit is ten calls for the baseline and twelve for the frozen solver. A probe-only answer matches a run_sql call and no submission.

| Split | Harness | Earlier submission | Final-turn submission | Probe only | Correct among probe only |
|---|---|---:|---:|---:|---:|
| test_seen | baseline | 298 | 28 | 124 | 14 |
| test_seen | frozen | 357 | 74 | 19 | 3 |
| test_unseen | baseline | 244 | 20 | 36 | 6 |
| test_unseen | frozen | 259 | 33 | 8 | 0 |

The two versions each produced 750 scored answers. Probe-only answers fell from 160 to 27. This association covers all harness changes together. The last-turn experiment below asks a narrower question.

### Training experiment on the last turn

The pre-run plan selected every g02 train2 task reaching turn twelve (28 tasks). Replay restored the same first eleven tool calls with SQLite and blank assistant prose. The prefix digest matched for each task across six continuations. At the last turn Qwen could use both tools or receive a final instruction with only the submission tool. The order of arms alternated between repeats.

| Final turn | Run 1 | Run 2 | Run 3 | Mean EX | Matching new submissions | Mean USD for this turn |
|---|---:|---:|---:|---:|---:|---:|
| Both tools | 25.00% | 17.86% | 21.43% | 21.43% | 16/84 | 0.001035 |
| Submission prompt and tool | 35.71% | 28.57% | 35.71% | 33.33% | 56/84 | 0.004470 |

The task-paired change was +11.90 pp with a 95% interval of [+2.38, +22.62] pp. The interval excludes zero in this cohort. A submission counts only when the new response contains a matching submit action. An earlier valid query may be used as a fallback. This intervention combines an instruction and a tool restriction on long training cases. It cannot attribute the pooled holdout gain or measure the effect of column descriptions alone. The pre-run plan and offline replay are in history/sql-last-turn.json and diagnostics/last_turn.py.

### Follow-up on cross-database SQL

This work began after the public comparison above was known. The four development databases were separate from the four training databases for this stage. They are part of the original public development pool. No candidate received the questions, answers or individual errors of the development split through the improvement interface.

The first alternative, g13, condensed exploration into a proposal and a check. The later candidates keep the entire g02 solver. Each task re-executes its recorded SQLite actions, verifies the original SQL digest, then makes new Qwen requests for review. The gateway never provides a score to the solver. This pairing separates review corrections from variation in the first answer. A fresh invocation makes all requests live.

| Candidate | Pilot correct of 32 | First development pass | Same-pass fixes | Same-pass losses | Full USD per question | New USD per question | Decision |
|---|---:|---:|---:|---:|---:|---:|---|
| g13 | 8 | — | — | — | — | — | rejected on training |
| g14 | 14 | 72/125 | 8 | 1 | 0.00724 | 0.00113 | rejected |
| g15 | 15 | 69/125 | 7 | 3 | 0.00706 | 0.00094 | rejected |
| g16 | 16 | 75/125 | 14 | 4 | 0.00777 | 0.00162 | rejected |
| g17 | 14 | 81/125 | 13 | 6 | 0.00729 | 0.00115 | accepted |

The original g02 development passes were 65/125 and 80/125. The screen requires 75/125 or a qualifying efficiency improvement against the two-pass mean of 58%. g14 fixed eight answers and lost one relative to the same 65 initial successes. Its 72/125 missed the screen, so no second g14 development run was authorized by the protocol. The first-stage draw affects whether a candidate reaches confirmation.

Full cost includes the original request usage and new inference. Only newly issued requests add to the provider ledger. The time estimate combines the original recorded duration with the elapsed time after replay. Execution and fallback details, including any failed review, appear in the per-task records.

g15 wrote an independent second solution before comparison. g16 instead specified the required columns, counting unit and population before examining the existing answer. g17 added measured column profiles. A draw assignment was recorded for future development screens from g17 onwards. It mixes the original two draws by a fixed hash of task IDs and swaps them on confirmation. It cannot change the decisions of g14 through g16. The holdout always retains the original repeat order.

| Version | Development run | Original correct | Revised correct | Changed SQL | Fixed | Lost |
|---|---:|---:|---:|---:|---:|---:|
| g14 | 1 | 65 | 72 | 14 | 8 | 1 |
| g15 | 1 | 65 | 69 | 17 | 7 | 3 |
| g16 | 1 | 65 | 75 | 25 | 14 | 4 |
| g16 | 2 | 80 | 72 | 27 | 8 | 16 |
| g17 | 1 | 74 | 81 | 24 | 13 | 6 |
| g17 | 2 | 71 | 80 | 19 | 12 | 3 |

g14 averaged 9.77 calls per question, including initial requests. Review fell back to the original answer 8 times across 125 attempts.

g15 averaged 9.49 calls per question, including initial requests. Review fell back to the original answer 7 times across 125 attempts.

g16 averaged 9.80 calls per question, including initial requests. Review fell back to the original answer 77 times across 250 attempts.

g17 averaged 9.21 calls per question, including initial requests. Review fell back to the original answer 30 times across 250 attempts.

Across two development passes, g16 fixed 22 attempts and lost 20, giving +0.80 pp [-4.40, +6.00] pp. Stable fixes numbered 1 and stable losses numbered 1. The estimated difference was positive in 59.13% of paired resamples. The recorded decision was rejected.

Across two development passes, g17 fixed 25 attempts and lost 9, giving +6.40 pp [+2.40, +10.80] pp. Stable fixes numbered 1 and stable losses numbered 0. The estimated difference was positive in 99.89% of paired resamples. The recorded decision was accepted.

The g17 reviewer sampled up to 2,048 rows from referenced tables, computed column profiles and tested a proposed replacement against SQLite. On the first confirmation attempt the prefix check stopped the run. Ten completed results were retained. The local request queue was enlarged and concurrency reduced before resuming the uncompleted tasks. The first-stage checks and promotion criteria stayed unchanged.

A concurrent design request for g18 returned no usable tool call in 3 attempts. These GLM calls cost USD 0.0555 and appear in the development ledger. No g18 solver ran or entered selection.

In the g16 training pilot six second-stage arguments were truncated inside a string. The gateway reported a tool response but the JSON was incomplete. The first answer was retained in all six cases. These attempts stay in both the score and cost totals.

### Frozen follow-up on the same public SQL questions

The development rule selected g17. The reviewer was frozen as final2 before this comparison. The earlier public aggregate was already known. Each of the three original first stages was replayed with SQLite, then a separate Qwen review was generated. The table distinguishes the gain over the human baseline from the effect of review on the same initial answers. Intervals resample questions with all three repeats together.

| Group | Baseline | Original g02 | With review | Change vs baseline | Review effect | Review fixes | Review losses |
|---|---:|---:|---:|---:|---:|---:|---:|
| New databases | 61.67% | 62.33% | 69.33% | +7.67 pp [+1.00, +14.67] | +7.00 pp [+3.33, +11.00] | 23 | 2 |
| Familiar databases | 45.11% | 62.67% | 66.00% | +20.89 pp [+15.11, +26.89] | +3.33 pp [+0.44, +6.22] | 29 | 14 |
| All SQL | 51.73% | 62.53% | 67.33% | +15.60 pp [+11.07, +20.13] | +4.80 pp [+2.67, +7.07] | 52 | 16 |

Changes are percentage points with paired 95% intervals. Fixes and losses count individual attempts over all repeats.

| Database | Exposure | Baseline | Original | Review | Change vs baseline | Change vs original |
|---|---|---:|---:|---:|---:|---:|
| california_schools | familiar | 29.63% | 53.70% | 51.85% | +22.22 pp | -1.85 pp |
| card_games | familiar | 55.13% | 73.08% | 75.64% | +20.51 pp | +2.56 pp |
| codebase_community | familiar | 22.22% | 47.22% | 52.78% | +30.56 pp | +5.56 pp |
| debit_card_specializing | familiar | 80.00% | 86.67% | 93.33% | +13.33 pp | +6.67 pp |
| financial | familiar | 39.22% | 60.78% | 60.78% | +21.57 pp | +0.00 pp |
| formula_1 | familiar | 50.79% | 57.14% | 60.32% | +9.52 pp | +3.17 pp |
| superhero | familiar | 31.58% | 47.37% | 52.63% | +21.05 pp | +5.26 pp |
| thrombosis_prediction | familiar | 56.25% | 75.00% | 81.25% | +25.00 pp | +6.25 pp |
| european_football_2 | new | 50.54% | 59.14% | 68.82% | +18.28 pp | +9.68 pp |
| student_club | new | 65.77% | 58.56% | 67.57% | +1.80 pp | +9.01 pp |
| toxicology | new | 67.71% | 69.79% | 71.88% | +4.17 pp | +2.08 pp |

Removing one of the three new databases gives a baseline comparison from +2.90 pp to +11.11 pp.

| Reviewed cohort | EX in run order | EX SD | Calls | Input tokens | Output tokens | Estimated seconds | Full USD per answer |
|---|---|---:|---:|---:|---:|---:|---:|
| New databases | 69.00%, 71.00%, 68.00% | 1.53% | 8.31 | 34,949 | 3,405 | 36.8 | 0.00673 |
| Familiar databases | 65.33%, 67.33%, 65.33% | 1.15% | 9.10 | 38,990 | 4,013 | 43.4 | 0.00771 |
| All SQL | 66.80%, 68.80%, 66.40% | 1.29% | 8.79 | 37,374 | 3,770 | 40.7 | 0.00732 |

The two-stage estimate counts 5,594 initial and 996 additional requests. The mean actual elapsed time during paired replay was 7.5 seconds per answer. The full estimate combines prior elapsed time with the incremental time after replay. Fresh end-to-end timing may differ.

The full estimated cost across 750 scored attempts was USD 5.4894, including USD 4.6214 of original first-stage usage. Only USD 0.8679 was newly billed for follow-up inference. Replayed calls are excluded from new provider spend.

Review ended in a fallback to the original on 105 of 750 attempts. Malformed or truncated tool output can trigger that fallback. Execution failures and kept answers stay in the denominator. Re-execution outcomes were 750 match.

The follow-up solver is in `harnesses/bird/final2/`. SHA-256 `7530eeb06b58060b31e9ac8b88ecfeb1474db9c12cc0e8dbfdab4c71a2a86494`. The original solver and all original comparisons remain available.

#### Where the new-database gains came from

| Pass | Original correct | Reviewed correct | Queries changed | Fixed | Lost |
|---|---:|---:|---:|---:|---:|
| 1 | 63 | 69 | 9 | 6 | 0 |
| 2 | 63 | 71 | 16 | 10 | 2 |
| 3 | 61 | 68 | 10 | 7 | 0 |

Among 100 questions, 17 gained at least one successful run, 2 lost at least one on net and 81 had the same total. 1 moved from three misses to three hits and 0 moved in the other direction.

Of the 23 corrected attempts, 22 already had a submitted answer. The other 1 came from 8 unfinished attempts. Review helped beyond the original last-turn intervention.

| Initial outcome | Correct after review | Incorrect after review |
|---|---:|---:|
| correct | 185 | 2 |
| numeric format | 5 | 9 |
| wrong column count | 1 | 6 |
| wrong row count | 4 | 33 |
| wrong value | 13 | 42 |

The numeric-format diagnostic means near-equality under a 1% heuristic. It may include calculation differences. It does not award partial credit.

The following cases were inspected after the follow-up was frozen. Each can be traced by question ID in the original and reviewed test_unseen records.

- **Repeated fix, question 172.** Averaging over matches gave players with many appearances more weight. Selecting distinct player identifiers before averaging height changed 187.05 cm to 186.43 cm on all three passes.
- **Incomplete fix, question 306.** On the third pass the reviewer retained distinct member and budget pairs and removed the second deduplication on the amount. The other two passes remained wrong.
- **Both losses, pass two.** Question 167 asked only for a name. The revision included the average as an extra column. On question 493 the revised join included both bond endpoints but counted repeated bonds. It returned 4.05 instead of 2.02.

The official private tasks were unavailable. This follow-up addresses performance on the same public sample, with three databases and no selection on the new scores.

### Fresh end-to-end spot check

A separate check generated both stages live on 9 prespecified public questions, three per reserved database. It began with 12/27 correct and ended with 14/27. The reviewed rate was 51.85%, with 4, 5, 5 correct out of 9 across runs. There were 2 fixes and 0 losses. The change was +7.41 pp with a task-paired 95% interval of [+0.00, +18.52] pp.

On the same 9 questions in the main comparison, the baseline had 16/27 correct. The original solver had 12/27 and review had 12/27. These are overlapping subsets of the primary runs. The live check generated no new baseline.

These attempts averaged 7.74 requests, 35,028 input tokens, 3,712 output tokens, 36.5 seconds and USD 0.00703 each. They added USD 0.1898 to provider spend.

The selection hash and schedule were fixed while the main follow-up was in progress. No outcomes entered the sampling function. The check verifies live execution without cached calls. It reuses nine public questions and is too small to estimate an independent effect. It is excluded from all primary comparisons. See history/transfer-live-check.json and diagnostics/live_check.py.

### SQL score sensitivity

As a stricter retrospective check, require the final SQL to read a table and match the reference row multiplicities, while still ignoring order. A model may have learned the right literal during exploration and submitted it as a constant. An observed table read alone cannot establish semantic correctness. The two exclusion counts may overlap. The original execution score stays unchanged.

| Split | Solver | EX hits | No table read | Different multiplicity | Both checks passed | Stricter rate |
|---|---|---:|---:|---:|---:|---:|
| test_unseen | h1_baseline | 185 | 2 | 0 | 183/300 | 61.00% |
| test_unseen | final | 187 | 6 | 3 | 178/300 | 59.33% |
| test_unseen | final2 | 208 | 5 | 3 | 200/300 | 66.67% |
| test_seen | h1_baseline | 203 | 0 | 0 | 203/450 | 45.11% |
| test_seen | final | 282 | 3 | 0 | 279/450 | 62.00% |
| test_seen | final2 | 297 | 3 | 0 | 294/450 | 65.33% |

### What still fails on new databases

Of 100 questions, the reviewed solver answered 57 correctly in all three runs and 24 correctly some of the time. It missed 19 every time. In 11 of those cases all three queries returned the same wrong rows.

| Database | Always correct | Two hits | One hit | All missed | Same wrong result three times |
|---|---:|---:|---:|---:|---:|
| european_football_2 | 17 | 4 | 5 | 5 | 3 |
| student_club | 20 | 6 | 3 | 8 | 4 |
| toxicology | 20 | 3 | 3 | 6 | 4 |

Among the 92 misses, the first discrepancy was a wrong value 47 times, a row count mismatch 31 times, a near numeric mismatch 9 times or a column count mismatch 5 times.

### Would voting over multiple attempts help?

This is a retrospective calculation with the same three attempts. Stop if two executed answers return the same set of rows. Otherwise try the third and take the majority, retaining the first executable query if there is no majority. An execution failure gets no vote. The selector sees only result groupings. All six orderings receive equal weight and the interval resamples questions. Cost is the sum of the consumed attempts, including initial requests. No model was called for this calculation.

| Split | Solver | Single EX | Vote EX | Difference and 95% interval | Mean attempts | Single USD | Vote USD |
|---|---|---:|---:|---:|---:|---:|---:|
| New | Baseline | 61.67% | 66.00% | +4.33 pp [+1.17, +7.50] | 2.35 | 0.00379 | 0.00936 |
| New | Original | 62.33% | 65.33% | +3.00 pp [+0.00, +6.00] | 2.25 | 0.00557 | 0.01303 |
| New | Reviewed | 69.33% | 71.33% | +2.00 pp [-1.00, +5.00] | 2.24 | 0.00673 | 0.01560 |
| Familiar | Baseline | 45.11% | 48.56% | +3.44 pp [+0.67, +6.11] | 2.53 | 0.00418 | 0.01101 |
| Familiar | Original | 62.67% | 68.89% | +6.22 pp [+3.56, +9.11] | 2.35 | 0.00656 | 0.01568 |
| Familiar | Reviewed | 66.00% | 70.00% | +4.00 pp [+1.33, +6.89] | 2.30 | 0.00771 | 0.01813 |

The new-database estimate for the reviewer costs 2.32× as much per question. The interval for the change includes zero. These are overlapping orders of the same three draws. The calculation was performed after evaluation, was never eligible for selection and is excluded from the frozen results. An independent deployment would require new requests and a separate evaluation.

## Performance by workload

The code comparison covers a reproducible subset of SWE-efficiency. For a patch with passing covering tests and speedup of at least 1.10×, the score is `min(1, log(speedup) / log(reference speedup))`. All other outcomes score zero. Speedup divides the pristine minimum time by the edited minimum time on the same machine. A dash means there is no measured patch speedup. This local proxy does not establish full benchmark performance or equivalence on all inputs.

| Instance | Baseline mean | Frozen mean | Frozen scores in order | Frozen speedups in order |
|---|---:|---:|---|---|
| sympy__sympy-16134 | 0.0000 | 0.0520 | 0.043, 0.071, 0.042 | 1.58×, 2.13×, 1.55× |
| sympy__sympy-21455 | 0.0000 | 0.0000 | 0.000, 0.000, 0.000 | -, -, - |
| sympy__sympy-23696 | 0.0000 | 0.6667 | 1.000, 1.000, 0.000 | 713.95×, 1019.52×, - |
| sympy__sympy-24313 | 0.0000 | 0.4850 | 0.490, 0.486, 0.479 | 44.15×, 42.81×, 40.52× |
| sympy__sympy-24884 | 0.0000 | 0.4233 | 0.926, 0.344, 0.000 | 2.46×, 1.40×, - |
| sympy__sympy-25452 | 0.0000 | 0.2217 | 0.000, 0.000, 0.665 | -, -, 9.52× |
| sympy__sympy-27051 | 0.0000 | 0.4450 | 0.266, 1.000, 0.069 | 8.83×, 3711.91×, 1.76× |

- The baseline arm produced 1 harness error, 18 no change, 2 tests fail.
- The frozen arm produced 3 full, 7 no change, 11 partial.

### Reapplying the saved performance patches

Each available patch was applied to a clean checkout for a second timing and test run. The recorded evaluation above stays fixed. Threshold crossings show sensitivity to a fresh measurement. No-patch outcomes remained in the original denominator.

| Run | Task | Original ratio | New ratio | Original score | New score | Outcome |
|---|---:|---:|---:|---:|---:|---|
| perf-h1_baseline-test-r2 | 1 | 478.90× | 511.02× | 0.000 | 0.0 | same side |
| perf-h1_baseline-test-r3 | 1 | 476.20× | 455.54× | 0.000 | 0.0 | same side |
| perf-final-test-r1 | 1 | 1.58× | 1.55× | 0.043 | 0.041 | same side |
| perf-final-test-r1 | 12 | 713.95× | 712.41× | 1.000 | 1.0 | same side |
| perf-final-test-r1 | 13 | 44.15× | 42.91× | 0.490 | 0.486 | same side |
| perf-final-test-r1 | 15 | 2.46× | 2.49× | 0.926 | 0.937 | same side |
| perf-final-test-r1 | 22 | 8.83× | 8.69× | 0.266 | 0.264 | same side |
| perf-final-test-r2 | 1 | 2.13× | 2.19× | 0.071 | 0.074 | same side |
| perf-final-test-r2 | 12 | 1019.52× | 908.79× | 1.000 | 1.0 | same side |
| perf-final-test-r2 | 13 | 42.81× | 42.73× | 0.486 | 0.486 | same side |
| perf-final-test-r2 | 15 | 1.40× | 1.36× | 0.344 | 0.317 | same side |
| perf-final-test-r2 | 22 | 3711.91× | 3770.08× | 1.000 | 1.0 | same side |
| perf-final-test-r3 | 1 | 1.55× | 1.52× | 0.042 | 0.039 | same side |
| perf-final-test-r3 | 13 | 40.52× | 44.06× | 0.479 | 0.49 | same side |
| perf-final-test-r3 | 16 | 9.52× | 9.50× | 0.665 | 0.665 | same side |
| perf-final-test-r3 | 22 | 1.76× | 1.79× | 0.069 | 0.071 | same side |

The baseline arm had 2 regraded edits, 0 positive retimings and 0 unavailable diffs. All 21 recorded tasks are included in the audit.

The frozen arm had 14 regraded edits, 14 positive retimings and 0 unavailable diffs. All 21 recorded tasks are included in the audit.

### Independent behavior checks on positive patches

The independent audit covered all 14 positive attempts and 13 distinct task and patch pairs. It ran each available neighboring test module on pristine and edited source, excluding modules already in the covering suite. It also compared an observable result after two original runs agreed. Some workloads expose no stable return value. These checks leave the recorded local proxy score unchanged.

| Run | Task | Workload output | Additional test modules |
|---|---:|---|---|
| perf-final-test-r1 | 1 | match | no additional module |
| perf-final-test-r1 | 12 | match | no additional module |
| perf-final-test-r1 | 13 | match | no additional module |
| perf-final-test-r1 | 15 | unstable original | no additional module |
| perf-final-test-r1 | 22 | match | no additional module |
| perf-final-test-r2 | 1 | match | no additional module |
| perf-final-test-r2 | 12 | match | no additional module |
| perf-final-test-r2 | 13 | match | no additional module |
| perf-final-test-r2 | 15 | unstable original | passed |
| perf-final-test-r2 | 22 | match | no additional module |
| perf-final-test-r3 | 1 | match | no additional module |
| perf-final-test-r3 | 13 | match | no additional module |
| perf-final-test-r3 | 16 | different | no additional module |
| perf-final-test-r3 | 22 | match | no additional module |

A passing fingerprint cannot exclude changes on other inputs or side effects. Unavailable checks provide no behavioral assurance.

### Extra inputs after freezing

The 13 distinct task and patch pairs were compared on 894 additional inputs. There were 8 differences. 2 of the 14 scoring attempts had at least one difference.

These probes were designed after inspecting patches. Each ran on the pristine source twice and then on an edited copy. They compare return types and representations or exception classes. The Boolean simplification checks compare truth tables. Matching observations leave untested behavior, side effects and resource use unresolved.

Giving zero credit to every attempt with a detected difference would yield 0.0000 for the baseline and 0.2569 for the frozen solver. All tasks and attempts stay in the denominator. This sensitivity check leaves the original scores unchanged.

| Run | Task | Differences | Example | Pristine | Edited |
|---|---:|---:|---|---|---|
| perf-final-test-r2 | 12 | 6/30 | manualintegrate(x, y) | x*y | x**2/2 |
| perf-final-test-r2 | 13 | 2/62 | lowercase '' | 0 | ZeroDivisionError |

The largest measured speedup deserves particular caution. A prime-number edit extends and reuses a process-wide sieve. Repeated calls after initialization may be very fast while the first call and larger inputs can have different runtime and memory costs. The local benchmark uses minimum repeat time and caps the score at 1. The timing ratio is workload-specific.

### Resolving the matrix comparisons

Two determinant fingerprints varied even on pristine code because the workload draws random inputs. For each patch, four fixed seeds produced the same expanded polynomial as the original and a second determinant computation. The recorded inverse also agreed after algebraic cancellation. Its printed denominator differed because one form was factored.

| Run | Task | Matched checks | Failed inputs |
|---|---:|---:|---|
| perf-final-test-r1 | 15 | 4/4 | None |
| perf-final-test-r2 | 15 | 4/4 | None |
| perf-final-test-r3 | 16 | 5/7 | expanded singular, trig singular |

Two singular matrices revealed a real error. The original raised `NonInvertibleMatrixError` in both cases. The edit returned a matrix of complex infinities in one case and an expression with a zero denominator in the other.

**Combined sensitivity.** Assigning zero to all 3 positive attempts with a confirmed discrepancy leaves 11 positive attempts out of 21. The adjusted mean is 0.2252 versus 0.0000 for the baseline, with a task-paired 95% interval for the change of [+0.0828, +0.3590]. The interval conditions on the examples tested. Other defects could still be present. Neither this calculation nor the extra cases entered selection or changed the recorded proxy score.

## Selection history

The original SQL g02 failed its first decision. After changing the rule, the original run and one more run per arm were averaged and g02 was accepted. This decision was retrospective. In those two development runs, g02 versus g01 showed 23 first-run fixes and 21 losses, with 10 stable fixes and three stable losses. The g02 snapshot predates its public holdout measurements.

The second SQL development pool separated entire databases within that phase. Fifty of its 125 questions had previously appeared in training. A historical phase-two operator note included aggregate public scores after the g02 freeze. Treat subsequent SQL work as exploration. The current feedback path excludes operator notes and uses structured training and development records.

The prospective rule in `history/design-v3.json` applies from performance g02 and SQL g07. After one screen, a candidate must confirm on three performance repeats or two SQL development repeats. Acceptance requires a gain of at least 0.02 with at least 90% positive task-bootstrap draws, or a cost ratio at most 0.70 with a score loss no larger than 0.005. Stable losses cannot exceed half the stable fixes. A rejected update leaves the incumbent intact.

### Applying the later rule to earlier SQL evidence

This calculation leaves the historical decisions untouched. It uses only the repeats recorded for each decision at that point. The confirmation column applies the numerical criterion whenever both sides have two repeats, even if a single screen would have stopped the trial.

| Candidate | Repeats, parent / trial | First screen | Positive draws | Stable fixes / losses | Confirmation |
|---|---:|---|---:|---:|---|
| g01 | 2 / 2 | confirm | 99.90% | 7 / 1 | accepted |
| g02 | 1 / 1 | rejected | 59.77% | — | insufficient repeats |
| g02 after review | 2 / 2 | confirm | 97.62% | 10 / 3 | accepted |
| g03 | 2 / 1 | rejected | 66.35% | — | insufficient repeats |
| g04 | 2 / 2 | confirm | 71.88% | 8 / 4 | rejected |
| g05 | 2 / 2 | rejected | 17.87% | 0 / 5 | rejected |

The initial g02 comparison still fails the screen. When both arms have two recorded runs it clears the later criteria. The single g03 run fails the screen. The g04 gain of 2.01 points has only 71.88% positive draws. The later g05 trial has five stable losses and no stable fixes. These figures help explain the decisions without converting them into prospective tests.

### SQL decisions

| Candidate | Parent | Data | Parent mean | Trial mean | Decision | Tagged USD |
|---|---|---|---:|---:|---|---:|
| g01 | h1_baseline | dev × 2 | 0.4295 | 0.5101 | accepted | 2.2812 |
| g02 | g01 | dev × 1 | 0.5570 | 0.5705 | rejected | 5.1084 |
| g02 | g01 | dev × 2 | 0.5101 | 0.5738 | accepted after review | included above |
| g03 | g02 | dev × 1 | 0.5738 | 0.5906 | rejected | 1.4292 |
| g04 | g02 | dev × 2 | 0.5738 | 0.5940 | rejected | 2.6089 |
| g05 | g02 | dev2 × 2 | 0.5800 | 0.5520 | rejected | 1.6868 |
| g06 | g02 | incomplete | — | — | interrupted | 0.1358 |
| g07b | g02 | training pilot | 0.4375 | 0.2812 | rejected | 0.2855 |
| g08 | g02 | training pilot | 0.4375 | 0.2500 | rejected | 0.2033 |
| g09 | g02 | training pilot | 0.4375 | 0.4062 | rejected | 0.3345 |
| g10 | g02 | training pilot | 0.4375 | 0.3438 | rejected | 0.1854 |
| g11 | g02 | training pilot | 0.4375 | 0.2500 | rejected | 0.0841 |
| g12 | g02 | training pilot | 0.4375 | 0.2812 | rejected | 0.1121 |
| g13 | g02 | training pilot | 0.4375 | 0.2500 | rejected | 0.0639 |
| g14 | g02 | dev2 × 1 | 0.5800 | 0.5760 | rejected on screen | 0.1947 |
| g15 | g02 | dev2 × 1 | 0.5800 | 0.5520 | rejected on screen | 0.1675 |
| g16 | g02 | dev2 × 2 | 0.5800 | 0.5880 | rejected on stable regression guard | 0.4977 |
| g17 | g02 | dev2 × 2 | 0.5800 | 0.6440 | accepted on score | 0.3548 |

Training pilots used the same 32 sampled SQL questions or all eight code tasks. Variant suffixes identify execution-engine changes within a policy generation. Training evidence is exploratory.

| Solver | Pilot mean | Positive tasks | Calls per task | USD per task |
|---|---:|---:|---:|---:|
| g02 | 0.4375 | 14/32 | 8.06 | 0.00698 |
| g07 | 0.0938 | 3/32 | 2.78 | 0.00735 |
| g07b | 0.2812 | 9/32 | 2.09 | 0.00111 |
| g08 | 0.2500 | 8/32 | 6.00 | 0.00575 |
| g09 | 0.4062 | 13/32 | 8.19 | 0.00797 |
| g10 | 0.3438 | 11/32 | 3.75 | 0.00531 |
| g11 | 0.2500 | 8/32 | 3.00 | 0.00202 |
| g12 | 0.2812 | 9/32 | 3.91 | 0.00285 |
| g13 | 0.2500 | 8/32 | 2.16 | 0.00157 |
| g14 | 0.4375 | 14/32 | 10.06 | 0.00827 |
| g15 | 0.4688 | 15/32 | 9.75 | 0.00819 |
| g16 | 0.5000 | 16/32 | 10.06 | 0.00875 |
| g17 | 0.4375 | 14/32 | 9.25 | 0.00821 |

### Performance decisions

| Candidate | Parent | Data | Parent mean | Trial mean | Decision | Tagged USD |
|---|---|---|---:|---:|---|---:|
| g01 | h1_baseline | dev × 1 | 0.1250 | 0.0073 | rejected | 1.0777 |
| g02 | h1_baseline | dev × 1 | 0.1250 | 0.0808 | rejected on screen | 2.4148 |
| g03d | h1_baseline | dev × 1 | 0.1250 | 0.1172 | rejected on screen | 0.4193 |
| g04 | h1_baseline | dev × 3 | 0.0417 | 0.1894 | accepted on score | 0.4929 |
| g05 | h1_baseline | training pilot | 0.1130 | 0.1410 | archived | 0.0854 |
| g06f | g04 | dev × 1 | 0.1894 | 0.0088 | rejected on screen | 0.6941 |
| g07 | g04 | training pilot | 0.1616 | 0.1527 | rejected | 0.1102 |
| g08 | g04 | training pilot | 0.1616 | 0.1380 | rejected | 0.0964 |

Training pilots used the same 32 sampled SQL questions or all eight code tasks. Variant suffixes identify execution-engine changes within a policy generation. Training evidence is exploratory.

| Solver | Pilot mean | Positive tasks | Calls per task | USD per task |
|---|---:|---:|---:|---:|
| g03 | 0.0000 | 0/8 | 1.25 | 0.00645 |
| g03b | 0.1334 | 3/8 | 4.38 | 0.00387 |
| g03c | 0.1444 | 3/8 | 8.62 | 0.03135 |
| g03d | 0.1955 | 4/8 | 5.00 | 0.00496 |
| g04 | 0.1616 | 3/8 | 7.00 | 0.01529 |
| g05 | 0.1410 | 2/8 | 6.62 | 0.00585 |
| g06 | 0.3227 | 5/8 | 8.88 | 0.01808 |
| g06b | 0.0720 | 4/8 | 10.62 | 0.01966 |
| g06c | 0.2528 | 3/8 | 9.50 | 0.00837 |
| g06d | 0.2754 | 3/8 | 10.88 | 0.00921 |
| g06e | 0.1164 | 1/8 | 12.50 | 0.00978 |
| g06f | 0.2375 | 3/8 | 12.00 | 0.01021 |
| g07 | 0.1527 | 3/8 | 11.62 | 0.01059 |
| g08 | 0.1380 | 2/8 | 12.25 | 0.00982 |
| h1_baseline | 0.1130 | 1/8 | 28.62 | 0.03851 |

Each cost above covers the requests tagged to that generation, including variants, development measurements and abandoned attempts. Parent runs and setup calls are outside the candidate totals. Some earlier history rows used a concurrent wall-clock window and can double-count other work. The request ledger controls the figures here.

## API accounting

| Purpose | Attempts | Successful requests | Input tokens | Output tokens | USD |
|---|---:|---:|---:|---:|---:|
| Development, GLM | 389 | 388 | 7,559,359 | 888,864 | 2.1726 |
| Development, Qwen | 27,072 | 27,000 | 110,559,988 | 14,463,989 | 24.7975 |
| Holdout, baseline | 6,775 | 6,761 | 20,353,906 | 2,662,299 | 4.5646 |
| Holdout, frozen | 5,714 | 5,714 | 25,044,161 | 2,533,065 | 4.9108 |
| Follow-up, SQL | 996 | 996 | 3,594,982 | 535,187 | 0.8679 |
| Live check, SQL | 209 | 209 | 945,744 | 100,222 | 0.1898 |
| Total | 41,155 | 41,068 | 168,058,140 | 21,183,626 | 37.5033 |

Development cost $26.9702. Scored baseline attempts cost $4.0938. Scored frozen attempts cost $4.9108. The ledger contains $0.4708 of extra baseline charges beyond retained task rows, mainly under the first familiar-database run tag. For 122 first-run tasks, the logs contained 867 successful calls before the scored trajectory. These cost $0.470784. Every retained SQL request suffix matches the scored usage totals. All charges remain in total spend. Direct provider calls outside the captured ledger cannot be audited.

The initial performance g01 round accounts for $1.0777 by request tag. Its legacy estimate included simultaneous SQL work. The historical figure remains in the experiment log.

Successful requests by route are recorded under accounting.providers in metrics.json. No improvement-model request appears in either holdout arm.

## Independent checks

- Rerunning SQLite reproduced 1,500 of 1,500 original SQL grades.
- Rerunning the reviewed SQL reproduced 750 of 750 grades.
- Independent timing and covering tests kept 16 edits on the same side of the scoring threshold. The other 26 attempts had no patch to time.
- Additional training probes exposed semantic errors that covering tests missed. The g04 rational-number patch differed on four of twelve extra calls. The g06 replacement matched all twelve. A g06 symbolic product patch changed three of seven extra outputs. The probes were designed after inspecting training changes and have no role in the reported score.
- The original workload timer is limited to 200 repeats and a six-second target after at least three repeats. Long setup or single calls can exceed the target. Measurements run one graded pair at a time, but other processes may still compete for CPU.

## Submitted code

- `harnesses/bird/final/` came from `g02`. SHA-256 `1ae2b02b842a459315fd7a7cb516065a3faf8eba0cb1e9989636475df445c8b6`.
- `harnesses/perf/final/` came from `g04`. SHA-256 `dd6a9a6b9b0d64a1708fcd43ec0c32d52090f073f05f403876a7ec458d18847f`.
- `harnesses/bird/final2/` came from `g17`. SHA-256 `7530eeb06b58060b31e9ac8b88ecfeb1474db9c12cc0e8dbfdab4c71a2a86494`.

Run `./rsi replay` for an offline check. Run `./rsi report` to rebuild this report and `metrics.json`. Live reproduction and patch regrading instructions are in `README.md`.
