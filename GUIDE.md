# A live walkthrough in five minutes

The original SQL comparison gained 81 correct answers over 750 attempts. Of those, 79 came from new questions on familiar databases and two came from three reserved databases. A subsequent frozen reviewer fixed 23 attempts and lost two on the three reserved databases, bringing their execution accuracy to 69.33%. Start with that gap and show how the review mechanism was tested. The English slides summarize the argument. The standalone Chinese walkthrough lets the audience change the displayed group and inspect the evidence.

For a short presentation, use slides 2–3 to establish the comparisons, 8–11 to explain review and the player example, 16–17 for code quality and 20–22 for cost and reproduction. Slides 12–13 cover robustness on new databases. The presenter notes point to the files behind each observation.

## 1. Start with a failure

```sh
./rsi demo --review
./rsi demo
```

The short demo uses three scripted replies and the frozen g17 solver. SQLite executes every query. Two loans for a 100-page book and one for a 400-page book yield 200 pages per loan. The question asks for the mean across borrowed books. A diagnostic query finds three loans but only two book IDs. Keeping each book once yields 250 pages. A third book with no loans is correctly omitted. The example illustrates the tool interface without contributing to any score.

The longer demo also shows a failed query and its SQLite error. The solver uses the error to try again. It then visits training examples and recorded model decisions.

On training question 79 the baseline spent ten calls and returned a list of languages. It ran without error but the user had asked for a total. In `harnesses/bird/final/harness.py`, open `solve` and find `SUBMIT_ONLY`. The last turn limits the model to a submission. The recorded g02 query sums the set sizes and uses an existence condition so each set contributes once.

The example motivates a controlled test. In the 28 training trajectories that reached turn twelve, the two arms saw the same previous tool actions and database observations. Each continued three times. The submission instruction and tool restriction together moved accuracy from 21.43% to 33.33%. The selected sample and the combined intervention limit the claim.

## 2. Follow one proposal through the controller

```sh
./rsi inspect --bench bird --candidate g02
./rsi inspect --bench perf --candidate g04
```

Use `--diff` for the source changes. The original SQL g02 decision was revisited after the rule changed. Both decisions remain visible. The later performance g04 trial illustrates the prospective protocol. Its three development passes averaged 0.1894 against 0.0417. This is development evidence, and one of its high-scoring training patches failed extra inputs.

| Question | Where to look |
|---|---|
| What does the stronger model receive? | `core/agent.py` gates tools by training membership. `core/policy.py` packages training outcomes, selected failures and reference edits. |
| What can it change? | The editor can modify a candidate folder. The structured path generates a typed policy consumed by a versioned execution engine. |
| What runs in the task process? | `core/runner.py` supplies a fresh directory and a restricted environment. `core/gateway.py` is the only route to the executor. |
| Can the model promote its own change? | `core/improve.py` saves the screen and `core/evidence.py` applies the comparison and regression guard. The incumbent changes only on acceptance. |
| Does the next proposal learn anything? | `core/search.py` passes earlier lessons and trial outcomes forward. `tests/test_search.py` exercises two consecutive rounds with scripted replies and real SQLite. |
| Which changes came from engineering? | Humans set up the tools, constraints and additional checks. GLM authored edits or policies. The comparison measures the combined system. |

## 3. Separate a useful repair from a successful selection

```sh
./rsi inspect --bench bird --candidate g14
./rsi inspect --bench bird --candidate g17
python3 -m diagnostics.last_turn
```

The initial g02 pass on the cross-database development set had 65 correct answers. The g14 reviewer fixed eight and lost one. That yields 72/125. The controller compared the new result with the two available g02 passes, which averaged 58%. It required 75/125 for score-based confirmation, so the candidate was rejected. This illustrates why a net gain over one particular draw can still miss the screen.

The command `./rsi replay` verifies the source of the initial answer, matching public actions, SQL digest and chargeable usage. For later reviewers, `history/transfer-pairing.json` defines a fixed split of the source draws starting with g17. The execution path in `core/prefix.py` only passes public tool actions to the sandbox. A fresh run calls Qwen for both stages. The original public comparison had already been seen, so subsequent transfer work must be reported separately.

Show why the later change earned a separate freeze. In the first development pass, g17 improved 74 correct answers to 81. Confirmation improved 71 to 80. Across both passes it fixed 25 attempts and lost nine. The gain was 6.40 points with a paired 95% interval of 2.40 to 10.80. One question improved on both repeats from two incorrect answers, and no question went from two correct to two incorrect. The training pilot had been flat at 14/32, so the development result mattered.

Then open `harnesses/bird/final2/harness.py` at `profiles` and `review`. The solver can see measured sample properties, earlier SQL results and a proposed alternative. It gets no correct-answer label. During evaluation, Qwen decides whether the evidence warrants a change. In public football question 172, an average over appearances gave 187.05 cm. Taking each player once gave 186.43 cm, the correct result on all three passes. The two new-database regressions in the entire sample involved an extra output column and a duplicated bond count.

Be explicit about the measurement. The two-stage estimate includes the original task usage. The paired review added USD 0.8679 of new inference to 750 original answers. The observed 7.00-point increase on new databases is a comparison with the first freeze. The increase over the human baseline is 7.67 points.

### Explain what the 69.33% means

```sh
python3.13 -m diagnostics.live_check
python3.13 -m diagnostics.sql_fidelity
python3.13 -m diagnostics.agreement
```

These commands read saved observations only. Each answers a different question.

- Could both stages run together? The separate live check used a fixed sample of nine of the 100 questions, each three times. It moved from 12/27 correct to 14/27. The original paired comparison on those same IDs went from 12/27 to 12/27. The historical baseline there scored 16/27. The live check used 209 Qwen calls and entered no selection decision.
- Does the gain survive stricter scoring? Requiring a final table read and matching duplicate counts reduced the original result to 178/300 and the reviewed result to 200/300. The difference is still 7.33 percentage points.
- Can more sampling repair the errors? Of 100 questions, 57 were always right, 24 varied and 19 were always wrong. For 11 of the latter, every run returned the same wrong rows. A retrospective majority vote estimates 71.33%, but the gain interval includes zero and cost rises by a factor of 2.32. Use the individual question browser in the Chinese walkthrough to inspect the three query pairs. The frozen solver performs one attempt with review.

## 4. Challenge the code-speed metric

```sh
./rsi inspect --bench perf --candidate g03d
./rsi inspect --bench perf --candidate g06f
```

The local performance proxy compares an edited checkout with its original revision. A positive score requires a speed ratio of at least 1.10 and passing covering tests. A reference solution sets the scale of the capped logarithmic score.

Ask what a passing test can miss. In the training example from the demo, the original six generated checks never ran the changed lines. Fourteen of the 20 expanded examples reached the edit, and nine differed. Another variant, g06f, matched all 46 extra examples on its three positive training patches but then scored just 0.0088 on its first development pass. Neither success on selected examples nor speed on training tasks predicts performance on other programs.

Open `provenance/behavior_checks.json` and `provenance/symbolic_checks.json`. All 14 positive attempts stayed positive when timed and tested again. Across 13 distinct edits, 894 comparisons exposed eight differences in two edits. For example, integrating `x` with respect to `y` should yield `x*y`. One fast path returned `x**2/2`. Another edit divided by zero on empty input. Additional matrix tests caught a third edit returning invalid inverses for singular matrices. The two determinant edits agreed on four fixed seeds. Counting all three known failures as zero gives 0.2252 instead of the benchmark's 0.3277, with the same denominator of 21.

## 5. Close with the recorded results

```sh
./rsi replay
./rsi cost
./rsi test
```

Each task contributes its mean over three runs. The paired bootstrap samples tasks with all their repeats. A database can still correlate multiple questions. Use the omit-one-database table in [RESULTS.md](RESULTS.md) to show that sensitivity. Use the per-workload results and regrading records to show how sensitive code scores are to individual programs and timings.

The recorded API total was USD 37.5033. Development used USD 26.9702 and evaluation used USD 10.5331. The cost display separates GLM development requests, Qwen experiments and final inference. Provider charges include interrupted requests and earlier baseline attempts that were set aside. Replay uses only local evidence. A full new run needs the environment and credentials described in [README.md](README.md) and incurs new charges.

## Evidence to open during questions

- `history/design-v3.json` and `history/*/screens/` contain the prospective criteria and first-pass decisions.
- `history/*/policies/` contains the model proposals and the training examples used to produce them.
- `runs/*/results.jsonl` contains one task result per line. Matching `traj/` files retain observable tool actions and usage.
- `provenance/selection.json` records why 23 of the 39 original SymPy candidates entered the comparison.
- `provenance/guard_replay.json` and `provenance/holdout_checks.json` distinguish training counterexamples from independent checks on frozen patches.
- `metrics.json` is the checked input to the report, slides and interactive walkthrough. The private evaluation of the project was unavailable.

