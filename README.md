<p align="center">
  <img src="assets/logo.png" alt="divpoint logo" width="160">
</p>

<h1 align="center">divpoint</h1>

<p align="center">
  <strong>Find the first step where two agent runs diverged — and why.</strong><br>
  A good run and a failed run of the same task, compared step by step.<br>
  divpoint pinpoints the divergence — <em>deterministically, without an LLM</em>.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-stdlib%20only-blue" alt="stdlib only">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <img src="https://img.shields.io/badge/LLM-not%20required-brightgreen" alt="no LLM">
  <img src="https://img.shields.io/badge/API%20key-none-brightgreen" alt="no API key">
  <img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0">
  <img src="https://img.shields.io/badge/version-1.0.0-orange" alt="v1.0.0">
  <img src="https://img.shields.io/badge/selftest-20%2F20%20passing-brightgreen" alt="selftest">
</p>

---

## What is divpoint?

divpoint is a single-file, pure-stdlib Python tool that compares two
JSONL transcripts of an agent performing the **same task** — typically
a known-good run (A) and a failed run (B) — and reports the **first
step where they diverge**, classified by cause.

Debugging a failed agent run usually means reading two long
transcripts side by side and guessing where things went wrong.
divpoint walks both step lists mechanically: it normalizes each step,
finds the first mismatch, checks whether the runs can be resynced
(a step was inserted or deleted), and names the difference. No model
is consulted; the same inputs always produce the same report.

## Transcript format

One JSON object per line; one object with a tool key is one step.
Blank lines are ignored. Lines without a tool key (chat messages,
metadata) are skipped but counted. A line that is not valid JSON is
a hard error (exit 2).

Each step's components are extracted from the first key present:

| Component | Keys (first present wins) |
|---|---|
| tool | `tool`, `name`, `action`, or nested `tool_call.name` |
| args | `args`, `arguments`, `input`, `params` (also inside `tool_call`) |
| result | `result`, `output`, `observation` |
| status | `status`, else `ok` (boolean → `ok`/`error`), else `error` (truthy → `error`) |

Before comparison, steps are canonicalized: ignored keys are stripped
(defaults: `timestamp`, `ts`, `time`, `duration_ms`, `id`, `step_id` —
from the step's top level and from the top level of the args/result
objects; add more with `--ignore-key`), string args that contain JSON
are parsed, and the step is serialized with sorted keys. Two steps
match iff their canonical forms are byte-identical.

## Classifications

| Kind | Meaning |
|---|---|
| `TOOL_CHANGED` | Same position, different tool |
| `ARGS_CHANGED` | Same tool, different arguments |
| `RESULT_CHANGED` | Same tool and args, different result |
| `STATUS_CHANGED` | Only the status differs |
| `STEP_INSERTED` | Run B has extra step(s); the runs resync within 3 steps |
| `STEP_DELETED` | A step in run A is missing from run B; the runs resync |
| `STEP_MISSING` | One run ended while the other still has steps |

At each mismatching position the check order is fixed: exact match,
then resync lookahead (insertion checked before deletion, smallest
offset first, window of 3), then the per-component classification
above.

## Quickstart

No installation, no dependencies — just Python 3.10+:

```bash
git clone https://github.com/jawaadalah/divpoint
cd divpoint
python3 divpoint.py selftest        # 20/20 checks, runs in seconds
```

Or install the `divpoint` command with pip:

```bash
pip install git+https://github.com/jawaadalah/divpoint
divpoint compare good-run.jsonl failed-run.jsonl
```

Exit codes: `0` = identical after normalization, `1` = divergence
found, `2` = usage or parse error. Add `--json` for the
machine-readable report, `--all` to list up to 20 divergences instead
of only the first, and `--ignore-result` to compare only
tool + args + status when results contain volatile data.

The full selftest suite runs from a repo checkout — after cloning,
run `python3 selftest.py`.

## Demo (real output)

Run B wrote different text at step 3 (timestamps differ on every line
of both files and are ignored by default):

```text
$ python3 divpoint.py compare good.jsonl bad.jsonl
divpoint 1.0.0 - transcript divergence check
  A: good.jsonl (5 steps, 0 non-step lines skipped)
  B: bad.jsonl (5 steps, 0 non-step lines skipped)
  verdict: DIVERGED (first divergence)
  step 3: ARGS_CHANGED
    A: {"args":{"path":"out.txt","text":"v1"},"result":"written","status":"ok","tool":"write_file"}
    B: {"args":{"path":"out.txt","text":"v2"},"result":"written","status":"ok","tool":"write_file"}
```

Run B did one extra step, then carried on identically — divpoint
resyncs instead of reporting every later step as changed:

```text
$ python3 divpoint.py compare good.jsonl inserted.jsonl
divpoint 1.0.0 - transcript divergence check
  A: good.jsonl (5 steps, 0 non-step lines skipped)
  B: inserted.jsonl (6 steps, 0 non-step lines skipped)
  verdict: DIVERGED (first divergence)
  step 3: STEP_INSERTED
    1 extra step(s) in run B at step 3
    A: (no step)
    B: {"args":{"path":"."},"result":["a.txt"],"status":"ok","tool":"list_dir"}
```

And when nothing meaningful differs:

```text
$ python3 divpoint.py compare good.jsonl good.jsonl
divpoint 1.0.0 - transcript divergence check
  A: good.jsonl (5 steps, 0 non-step lines skipped)
  B: good.jsonl (5 steps, 0 non-step lines skipped)
  verdict: IDENTICAL (5 steps match after normalization)
```

## Honest limits

- **Index-based alignment assumes the same intended task.** divpoint
  compares step *i* of A with step *i* of B (with resync for inserted
  or deleted steps). Two runs that legitimately took different routes
  will be reported as diverged — that is the tool working as designed,
  not a judgment that either run is wrong.
- **No semantic similarity.** Matching is canonical byte equality
  after normalization. A result reworded by the model, or a number
  that changed from `1` to `1.0`, is a difference. Use
  `--ignore-key` / `--ignore-result` for fields you know are volatile.
- **The resync window is a heuristic of 3 steps.** An insertion or
  deletion larger than 3 steps, or two edits close together, can
  defeat resync; the divergence is then reported as a component
  change at that position, and later steps may cascade in `--all`
  mode.
- **Only the documented keys are extracted.** A transcript format
  whose tool calls use other key names will have its lines counted
  as non-steps (watch the skipped-line count in the report).
- Step display in the human report is trimmed to 300 characters;
  the `--json` report always carries the full step components.

## License

Apache-2.0 — see [LICENSE](LICENSE).
