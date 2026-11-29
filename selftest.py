#!/usr/bin/env python3
"""selftest - built-in test suite for divpoint.

Builds fixture JSONL transcripts in code, runs divpoint.py against
them as a subprocess, and checks exit codes, classifications, and
step numbers. Pure standard library. Exits non-zero on any failure.
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "divpoint.py")

RESULTS = []


def check(name, condition, extra=""):
    RESULTS.append((name, bool(condition)))
    print("%s %s %s" % ("ok  " if condition else "FAIL", name, extra))


def step(tool, args=None, result=None, status="ok", **extra):
    obj = {"tool": tool}
    if args is not None:
        obj["args"] = args
    if result is not None:
        obj["result"] = result
    if status is not None:
        obj["status"] = status
    obj.update(extra)
    return obj


def base_run():
    return [
        step("read_file", {"path": "a.txt"}, "content-a"),
        step("search", {"q": "needle"}, ["hit"]),
        step("write_file", {"path": "out.txt", "text": "v1"}, "written"),
        step("run_tests", {}, "pass"),
        step("finish", {"summary": "done"}, "done"),
    ]


def to_jsonl(objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def run_cli(a_text, b_text, *extra_args):
    """Run divpoint compare on two transcript texts; return (rc, report, stdout)."""
    with tempfile.TemporaryDirectory() as tmp:
        a_path = os.path.join(tmp, "a.jsonl")
        b_path = os.path.join(tmp, "b.jsonl")
        with open(a_path, "w", encoding="utf-8") as fh:
            fh.write(a_text)
        with open(b_path, "w", encoding="utf-8") as fh:
            fh.write(b_text)
        proc = subprocess.run(
            [sys.executable, TOOL, "compare", a_path, b_path, "--json",
             *extra_args],
            capture_output=True, text=True)
        report = None
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            pass
        return proc.returncode, report, proc.stdout


def first_kind(report):
    if report and report.get("divergences"):
        return report["divergences"][0].get("kind")
    return None


def first_step(report):
    if report and report.get("divergences"):
        return report["divergences"][0].get("step")
    return None


def main():
    base = base_run()
    base_text = to_jsonl(base)

    # 1. Identical runs.
    rc, rep, _ = run_cli(base_text, base_text)
    check("identical runs -> exit 0", rc == 0 and rep["identical"])

    # 2. Args changed at step 3.
    mod = base_run()
    mod[2] = step("write_file", {"path": "out.txt", "text": "v2"}, "written")
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("args changed at step 3 -> ARGS_CHANGED step 3",
          rc == 1 and first_kind(rep) == "ARGS_CHANGED"
          and first_step(rep) == 3)

    # 3. Tool changed at step 2.
    mod = base_run()
    mod[1] = step("grep", {"q": "needle"}, ["hit"])
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("tool changed -> TOOL_CHANGED step 2",
          rc == 1 and first_kind(rep) == "TOOL_CHANGED"
          and first_step(rep) == 2)

    # 4. Result changed at step 4.
    mod = base_run()
    mod[3] = step("run_tests", {}, "fail: 2 tests")
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("result changed -> RESULT_CHANGED step 4",
          rc == 1 and first_kind(rep) == "RESULT_CHANGED"
          and first_step(rep) == 4)

    # 5. Status-only change at step 5.
    mod = base_run()
    mod[4] = step("finish", {"summary": "done"}, "done", status="error")
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("status-only change -> STATUS_CHANGED step 5",
          rc == 1 and first_kind(rep) == "STATUS_CHANGED"
          and first_step(rep) == 5)

    # 6. B truncated -> STEP_MISSING at len(B)+1.
    rc, rep, _ = run_cli(base_text, to_jsonl(base_run()[:3]))
    check("B truncated -> STEP_MISSING at step 4",
          rc == 1 and first_kind(rep) == "STEP_MISSING"
          and first_step(rep) == 4)

    # 7. A truncated -> STEP_MISSING at step 4.
    rc, rep, _ = run_cli(to_jsonl(base_run()[:3]), base_text)
    check("A truncated -> STEP_MISSING at step 4",
          rc == 1 and first_kind(rep) == "STEP_MISSING"
          and first_step(rep) == 4)

    # 8. Extra step inserted in B at step 3 -> STEP_INSERTED, resyncs.
    mod = base_run()
    mod.insert(2, step("list_dir", {"path": "."}, ["a.txt"]))
    rc, rep, _ = run_cli(base_text, to_jsonl(mod), "--all")
    check("extra step in B -> STEP_INSERTED step 3, only divergence",
          rc == 1 and first_kind(rep) == "STEP_INSERTED"
          and first_step(rep) == 3 and len(rep["divergences"]) == 1)

    # 9. Step deleted from B -> STEP_DELETED, resyncs.
    mod = base_run()
    del mod[1]
    rc, rep, _ = run_cli(base_text, to_jsonl(mod), "--all")
    check("step deleted from B -> STEP_DELETED step 2, only divergence",
          rc == 1 and first_kind(rep) == "STEP_DELETED"
          and first_step(rep) == 2 and len(rep["divergences"]) == 1)

    # 10. Timestamp / id / step_id-only differences -> identical.
    mod = [dict(s, timestamp="2026-01-01T00:00:0%dZ" % n,
                id="x%d" % n, step_id=n, duration_ms=10 + n)
           for n, s in enumerate(base_run())]
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("timestamp/id-only differences -> identical",
          rc == 0 and rep["identical"])

    # 11. Volatile key inside args: divergence without --ignore-key.
    mod = base_run()
    mod[0] = step("read_file", {"path": "a.txt", "nonce": "zzz"},
                  "content-a")
    mod[1] = step("search", {"q": "needle"}, ["hit"])
    base_nonce = base_run()
    base_nonce[0] = step("read_file", {"path": "a.txt", "nonce": "aaa"},
                         "content-a")
    rc, rep, _ = run_cli(to_jsonl(base_nonce), to_jsonl(mod))
    check("volatile args key -> ARGS_CHANGED without --ignore-key",
          rc == 1 and first_kind(rep) == "ARGS_CHANGED")

    # 12. Same pair with --ignore-key nonce -> identical.
    rc, rep, _ = run_cli(to_jsonl(base_nonce), to_jsonl(mod),
                         "--ignore-key", "nonce")
    check("--ignore-key nonce -> identical", rc == 0 and rep["identical"])

    # 13. --all finds two separate divergences.
    mod = base_run()
    mod[1] = step("search", {"q": "other"}, ["hit"])
    mod[3] = step("run_tests", {}, "fail")
    rc, rep, _ = run_cli(base_text, to_jsonl(mod), "--all")
    kinds = [d["kind"] for d in rep["divergences"]] if rep else []
    check("--all finds 2 divergences (ARGS_CHANGED + RESULT_CHANGED)",
          rc == 1 and kinds == ["ARGS_CHANGED", "RESULT_CHANGED"])

    # 14. Default (no --all) reports only the first divergence.
    rc, rep, _ = run_cli(base_text, to_jsonl(mod))
    check("default reports only the first divergence",
          rc == 1 and rep is not None and len(rep["divergences"]) == 1)

    # 15. Invalid JSON line -> exit 2.
    bad = base_text + "{not json\n"
    rc, rep, _ = run_cli(base_text, bad)
    check("invalid JSON line -> exit 2", rc == 2)

    # 16. Missing input file -> exit 2.
    proc = subprocess.run(
        [sys.executable, TOOL, "compare", "/nonexistent/a.jsonl",
         "/nonexistent/b.jsonl"],
        capture_output=True, text=True)
    check("missing file -> exit 2", proc.returncode == 2)

    # 17. Non-step lines are skipped and counted; blank lines tolerated.
    a_lines = ['{"role": "user", "content": "do it"}', ""]
    a_lines += [json.dumps(s) for s in base_run()]
    b_lines = [json.dumps(s) for s in base_run()]
    rc, rep, _ = run_cli("\n".join(a_lines) + "\n",
                         "\n".join(b_lines) + "\n")
    check("non-step lines skipped (counted), blank lines tolerated",
          rc == 0 and rep["a"]["skipped_lines"] == 1
          and rep["a"]["steps"] == 5)

    # 18. --ignore-result makes a result-only difference identical.
    mod = base_run()
    mod[3] = step("run_tests", {}, "totally different output")
    rc, rep, _ = run_cli(base_text, to_jsonl(mod), "--ignore-result")
    check("--ignore-result -> result-only difference is identical",
          rc == 0 and rep["identical"])

    # 19. Human output names the classification and step.
    with tempfile.TemporaryDirectory() as tmp:
        a_path = os.path.join(tmp, "a.jsonl")
        b_path = os.path.join(tmp, "b.jsonl")
        mod = base_run()
        mod[2] = step("write_file", {"path": "out.txt", "text": "v2"},
                      "written")
        with open(a_path, "w", encoding="utf-8") as fh:
            fh.write(base_text)
        with open(b_path, "w", encoding="utf-8") as fh:
            fh.write(to_jsonl(mod))
        proc = subprocess.run(
            [sys.executable, TOOL, "compare", a_path, b_path],
            capture_output=True, text=True)
    check("human output shows ARGS_CHANGED at step 3, exit 1",
          proc.returncode == 1 and "ARGS_CHANGED" in proc.stdout
          and "step 3" in proc.stdout and "DIVERGED" in proc.stdout)

    # 20. OpenAI-style shapes: tool_call.name + JSON-string arguments.
    a2 = [{"tool_call": {"name": "search",
                         "arguments": "{\"q\": \"needle\"}"},
           "output": ["hit"], "timestamp": "t1"}]
    b2 = [{"tool_call": {"name": "search",
                         "arguments": "{\"q\": \"other\"}"},
           "output": ["hit"], "timestamp": "t2"}]
    rc, rep, _ = run_cli(to_jsonl(a2), to_jsonl(b2))
    check("tool_call.name + string arguments -> ARGS_CHANGED",
          rc == 1 and first_kind(rep) == "ARGS_CHANGED")

    passed = sum(1 for _, ok in RESULTS if ok)
    print("selftest: %d/%d passed" % (passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
