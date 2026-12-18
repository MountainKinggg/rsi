# Round {round}

## Current best harness: `{parent}`
Hidden development score: {dev_score} (mean of {dev_runs} run(s)).
Training tasks: {train_score} ({train_pass}/{train_n}).
Per task on training: {calls} model calls, {ptok} prompt tokens, {ctok} output tokens, {secs} s, ${cost}.

Training result by outcome:
{why_table}

Training result by database:
{db_table}

## History of earlier rounds
{history}

## Lessons learned so far
{lessons}

Files of the candidate harness (a copy of `{parent}`): {files}

## Acceptance
One development screen checks for a score increase of {margin}, or a cost ratio no larger than
{cost_ratio} with score loss no larger than {loss}. A promising result then needs {confirm_runs}
runs per arm. For the score route, the mean gain must reach {margin} and at least {confidence}
of paired task bootstrap draws must be positive. The efficiency route must retain both of its
margins. Both routes reject a change when stable losses exceed half of stable fixes. A stable
fix moves from zero on every parent run to positive on every candidate run. A loss reverses it.
Avoid relying on a lucky edit. Make the change work on different inputs and handle errors.

You have {max_steps} tool steps and {run_budget} training-task runs in this round. Plan them: at most
about 20 steps for reading evidence, then edit, test with `run_tasks`, and call `finish` yourself.
