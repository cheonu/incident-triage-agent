# How to explain code to Che

Che asked for this style after the grading rules session. Use it for any
explanation of a function, a module, or a design.

## 1. Outline first

Start with a short skeleton of the code: one line per step, each with a
comment naming what that step covers. Hide the details behind well-named
helpers, so the whole flow fits on one screen.

```python
def assess_cluster(deployment, pods, *, restart_settle_seconds):
    cannot_judge = early_exit(deployment, pods)       # rules 1 to 2
    if cannot_judge:
        return cannot_judge
    cautions = stale_generation(deployment)           # rule 3
    down = down_reasons(deployment, pod_list)         # rules 4 to 6
    ...
```

## 2. A table that maps cases to steps

After the outline, a short table: each real situation, and which step
handles it. The reader sees why each part exists before reading any of it.

## 3. Details one piece at a time

Open one helper or one block only when it is needed, show it, and explain
it with real values from this project (fixture data, live results).

## 4. Name the complexity honestly

Say which complexity is real (a case that must be handled) and which is
avoidable (layout, naming, one function doing several jobs), and offer the
fix for the avoidable part.

## Still applies

Plain language, short sentences, one idea at a time, no em dashes. Che
writes the most instructive part himself where it is safe, and a check
question ends each unit.
