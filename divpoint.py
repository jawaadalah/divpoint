#!/usr/bin/env python3
"""divpoint - a deterministic first-divergence finder for agent runs.

Given two JSONL transcripts of an agent performing the SAME task (for
example a known-good run and a failed run), divpoint finds the FIRST
step where they diverge and classifies why: the tool changed, the args
changed, the result changed, only the status changed, a step was
inserted or deleted, or one run simply ended early.

Comparison is canonical byte equality after normalization - no LLM, no
semantic similarity judging, no network. Single file, pure Python
standard library.

Exit codes: 0 = identical after normalization, 1 = divergence found,
2 = usage or parse error.
"""

import argparse
import json
import os
import subprocess
import sys

VERSION = "1.0.0"

DEFAULT_IGNORE = ["timestamp", "ts", "time", "duration_ms", "id", "step_id"]
RESYNC_WINDOW = 3
MAX_DIVERGENCES = 20
TRIM = 300

TOOL_KEYS = ("tool", "name", "action")
ARGS_KEYS = ("args", "arguments", "input", "params")
RESULT_KEYS = ("result", "output", "observation")
STATUS_KEYS = ("status", "ok", "error")


class ParseError(Exception):
    """A transcript line could not be parsed (exit 2)."""


# ------------------------------------------------------------ extraction

def _first_present(obj, keys):
    for key in keys:
        if key in obj:
            return True, obj[key]
    return False, None


def _strip_ignored(value, ignore):
    """Remove ignored keys from the top level of a dict value."""
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in ignore}
    return value


def _maybe_parse_json_string(value):
    """Tool args often arrive as a JSON string; parse when possible."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def extract_step(obj, ignore):
    """Extract the canonical step components from one parsed line.

    Returns None when the line carries no tool key at all (a non-step
    line, e.g. a chat message), otherwise a dict with the components
    that were present: tool, args, result, status.
    """
    if not isinstance(obj, dict):
        return None
    obj = _strip_ignored(obj, ignore)

    found, tool = _first_present(obj, TOOL_KEYS)
    args_found, args = _first_present(obj, ARGS_KEYS)
    call = obj.get("tool_call")
    if isinstance(call, dict):
        if not found:
            found, tool = _first_present(call, ("name",))
            if not found and isinstance(call.get("function"), dict):
                found, tool = _first_present(call["function"], ("name",))
        if not args_found:
            args_found, args = _first_present(
                call, ("arguments", "args", "input", "params"))
            if not args_found and isinstance(call.get("function"), dict):
                args_found, args = _first_present(
                    call["function"], ("arguments", "args"))
    if not found:
        return None

    step = {"tool": tool}
    if args_found:
        step["args"] = _strip_ignored(_maybe_parse_json_string(args), ignore)
    found_r, result = _first_present(obj, RESULT_KEYS)
    if found_r:
        step["result"] = _strip_ignored(result, ignore)
    # Status: an explicit "status" wins; an "ok" boolean maps to
    # "ok"/"error"; a truthy "error" means the step failed.
    if "status" in obj:
        step["status"] = obj["status"]
    elif "ok" in obj:
        step["status"] = "ok" if obj["ok"] else "error"
    elif "error" in obj:
        step["status"] = "error" if obj["error"] else "ok"
    return step


def canonical(step, ignore_result=False):
    """Canonical string form of a step: sorted keys, compact separators."""
    view = {k: v for k, v in step.items()
            if not (ignore_result and k == "result")}
    return json.dumps(view, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def load_transcript(path, ignore):
    """Parse a JSONL transcript into (steps, skipped_line_count)."""
    steps = []
    skipped = 0
    try:
        fh = open(path, "r", encoding="utf-8")
    except OSError as exc:
        raise ParseError("cannot read %s: %s" % (path, exc.strerror or exc))
    with fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                raise ParseError("%s line %d: invalid JSON (%s)"
                                 % (path, lineno, exc.msg))
            step = extract_step(obj, ignore)
            if step is None:
                skipped += 1
            else:
                steps.append(step)
    return steps, skipped


# ------------------------------------------------------------ comparison

def _classify_change(a_step, b_step, ignore_result):
    """Classify a same-position difference, in a fixed check order."""
    if a_step.get("tool") != b_step.get("tool"):
        return "TOOL_CHANGED"
    if a_step.get("args") != b_step.get("args"):
        return "ARGS_CHANGED"
    if not ignore_result and a_step.get("result") != b_step.get("result"):
        return "RESULT_CHANGED"
    return "STATUS_CHANGED"


def compare(a_steps, b_steps, ignore_result=False, find_all=False):
    """Walk both step lists; return a list of divergence dicts.

    Deterministic order at each mismatching position: exact equality,
    then resync lookahead (insertion in B / deletion from B, smallest
    offset first, insertion checked before deletion at each offset),
    then per-component classification.
    """
    a_canon = [canonical(s, ignore_result) for s in a_steps]
    b_canon = [canonical(s, ignore_result) for s in b_steps]
    divs = []
    i = j = 0
    while True:
        if i >= len(a_steps) and j >= len(b_steps):
            break
        if i >= len(a_steps) or j >= len(b_steps):
            # One run ended; the other still has steps.
            longer = "B" if j < len(b_steps) else "A"
            remaining = (len(b_steps) - j) if longer == "B" \
                else (len(a_steps) - i)
            divs.append({
                "step": min(i, j) + 1,
                "step_a": i + 1 if i < len(a_steps) else None,
                "step_b": j + 1 if j < len(b_steps) else None,
                "kind": "STEP_MISSING",
                "detail": "run %s ended; run %s has %d more step(s)"
                          % ("A" if longer == "B" else "B", longer,
                             remaining),
                "a": a_steps[i] if i < len(a_steps) else None,
                "b": b_steps[j] if j < len(b_steps) else None,
            })
            break
        if a_canon[i] == b_canon[j]:
            i += 1
            j += 1
            continue
        # Resync lookahead: extra step(s) on one side?
        resync = None
        for k in range(1, RESYNC_WINDOW + 1):
            if j + k < len(b_steps) and a_canon[i] == b_canon[j + k]:
                resync = ("STEP_INSERTED", k, "b")
                break
            if i + k < len(a_steps) and b_canon[j] == a_canon[i + k]:
                resync = ("STEP_DELETED", k, "a")
                break
        if resync is not None:
            kind, k, side = resync
            if side == "b":
                divs.append({
                    "step": j + 1, "step_a": i + 1, "step_b": j + 1,
                    "kind": kind,
                    "detail": "%d extra step(s) in run B at step %d"
                              % (k, j + 1),
                    "a": None, "b": b_steps[j],
                })
                j += k
            else:
                divs.append({
                    "step": i + 1, "step_a": i + 1, "step_b": j + 1,
                    "kind": kind,
                    "detail": "%d step(s) in run A missing from run B "
                              "at step %d" % (k, i + 1),
                    "a": a_steps[i], "b": None,
                })
                i += k
        else:
            divs.append({
                "step": i + 1 if i == j else None,
                "step_a": i + 1, "step_b": j + 1,
                "kind": _classify_change(a_steps[i], b_steps[j],
                                         ignore_result),
                "detail": None,
                "a": a_steps[i], "b": b_steps[j],
            })
            i += 1
            j += 1
        if not find_all or len(divs) >= MAX_DIVERGENCES:
            break
    return divs


# ------------------------------------------------------------ reporting

def _trim(text, limit=TRIM):
    if len(text) > limit:
        return text[:limit - 3] + "..."
    return text


def _step_line(step, ignore_result):
    if step is None:
        return "(no step)"
    return _trim(canonical(step, ignore_result))


def print_human(a_path, a_steps, a_skip, b_path, b_steps, b_skip,
                divs, ignore_result, find_all=False):
    print("divpoint %s - transcript divergence check" % VERSION)
    print("  A: %s (%d steps, %d non-step lines skipped)"
          % (a_path, len(a_steps), a_skip))
    print("  B: %s (%d steps, %d non-step lines skipped)"
          % (b_path, len(b_steps), b_skip))
    if not divs:
        print("  verdict: IDENTICAL (%d steps match after normalization)"
              % len(a_steps))
        return
    if find_all:
        print("  verdict: DIVERGED (%d divergence(s))" % len(divs))
    else:
        print("  verdict: DIVERGED (first divergence)")
    for d in divs:
        where = d["step"] if d["step"] is not None else (
            "A step %s / B step %s" % (d["step_a"], d["step_b"]))
        print("  step %s: %s" % (where, d["kind"]))
        if d.get("detail"):
            print("    %s" % d["detail"])
        print("    A: %s" % _step_line(d["a"], ignore_result))
        print("    B: %s" % _step_line(d["b"], ignore_result))


def run_compare(args):
    ignore = set(DEFAULT_IGNORE) | set(args.ignore_key or [])
    try:
        a_steps, a_skip = load_transcript(args.a, ignore)
        b_steps, b_skip = load_transcript(args.b, ignore)
    except ParseError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    divs = compare(a_steps, b_steps, ignore_result=args.ignore_result,
                   find_all=args.all)
    if args.json:
        report = {
            "tool": "divpoint",
            "version": VERSION,
            "a": {"file": args.a, "steps": len(a_steps),
                  "skipped_lines": a_skip},
            "b": {"file": args.b, "steps": len(b_steps),
                  "skipped_lines": b_skip},
            "identical": not divs,
            "divergences": divs,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_human(args.a, a_steps, a_skip, args.b, b_steps, b_skip,
                    divs, args.ignore_result, args.all)
    return 0 if not divs else 1


# ------------------------------------------------------------ entry point

def build_parser():
    parser = argparse.ArgumentParser(
        prog="divpoint",
        description="Find the first step where two agent run transcripts "
                    "diverged, and classify why. Deterministic canonical "
                    "comparison - no LLM, no network.")
    sub = parser.add_subparsers(dest="command")

    cmp_ = sub.add_parser("compare", help="compare two JSONL transcripts")
    cmp_.add_argument("a", help="first transcript (e.g. the good run)")
    cmp_.add_argument("b", help="second transcript (e.g. the failed run)")
    cmp_.add_argument("--ignore-key", action="append", default=[],
                      help="extra key to strip before comparison "
                           "(repeatable); defaults already strip: %s"
                           % ", ".join(DEFAULT_IGNORE))
    cmp_.add_argument("--ignore-result", action="store_true",
                      help="compare only tool + args + status")
    cmp_.add_argument("--all", action="store_true",
                      help="list all divergences (up to %d), not just "
                           "the first" % MAX_DIVERGENCES)
    cmp_.add_argument("--json", action="store_true",
                      help="print the machine-readable JSON report")

    sub.add_parser("selftest", help="run the built-in test suite")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "compare":
        return run_compare(args)
    if args.command == "selftest":
        here = os.path.dirname(os.path.abspath(__file__))
        return subprocess.run(
            [sys.executable, os.path.join(here, "selftest.py")]).returncode
    build_parser().print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
