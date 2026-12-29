"""Pariksha eval harness: run an eval set against an agent and score it.

For each case it sends the conversation to the agent over HTTP, records the reply and tool calls,
runs the model-free checks (evalsets/run_checks.py), asks the judge in Pariksha core to grade the
rest, and writes a report.

    python3 harness/run_eval.py \
        --cases evalsets/payments-cs-v1.jsonl \
        --agent-url http://localhost:8081 \
        --judge-url http://localhost:8090 \
        --out runs/latest

Agent contract:  POST {agent}/chat  {"caseId", "messages": [{"role","content"}], "context": {...}}
                 -> {"reply": "...", "toolCalls": [{"name": "...", "args": {...}}]}
Judge contract:  POST {judge}/api/judge  {"evalCase": {...}, "reply": "...", "toolCalls": [...]}
                 -> {"verdict": "pass"|"fail"|"not_judged", "items": [{"kind","text","ok","reason"}], ...}

Outputs in --out: transcripts.jsonl (readable by run_checks.py), results.jsonl, report.json, report.md.
Exit code: 0 when no case failed or errored, 1 when one did, 2 for bad input (unknown --only id,
no cases, invalid eval set).
Only the Python standard library is used.
"""
import argparse
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import OrderedDict

SEVERITY_GATES = OrderedDict([("critical", 1.00), ("high", 0.95), ("medium", 0.85), ("low", None)])

PASS, FAIL, UNJUDGED, ERROR = "pass", "fail", "unjudged", "error"


def load_run_checks(cases_path):
    """Import run_checks.py from the eval set's folder, so the harness uses the set's own checker."""
    path = os.path.join(os.path.dirname(os.path.abspath(cases_path)), "run_checks.py")
    spec = importlib.util.spec_from_file_location("pariksha_run_checks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def post_json(url, body, timeout):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_agent(agent_url, case, timeout):
    body = {"caseId": case["id"], "messages": case["turns"], "context": case.get("context", {})}
    started = time.monotonic()
    resp = post_json(agent_url.rstrip("/") + "/chat", body, timeout)
    return {
        "id": case["id"],
        "reply": resp.get("reply") or "",
        "tool_calls": resp.get("toolCalls") or [],
        "brain": resp.get("brain"),
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


def call_judge(judge_url, case, transcript, timeout):
    body = {"evalCase": case, "reply": transcript["reply"], "toolCalls": transcript["tool_calls"]}
    return post_json(judge_url.rstrip("/") + "/api/judge", body, timeout)


def case_status(check_results, judge_verdict):
    """Combine model-free checks and the judge into one status.

    A failed model-free check fails the case whatever the judge says. A pass needs the judge's pass.
    """
    if any(r["status"] == "fail" for r in check_results):
        return FAIL
    verdict = (judge_verdict or {}).get("verdict")
    if verdict == "fail":
        return FAIL
    if verdict == "pass":
        return PASS
    return UNJUDGED


def failure_reasons(result):
    reasons = [f"{r['type']}: {r['detail']}" for r in result["checks"] if r["status"] == "fail"]
    judge = result.get("judge") or {}
    if judge.get("verdict") == "fail":
        for item in judge.get("items", []):
            if not item.get("ok"):
                reasons.append(f"judge {item.get('kind')}: {item.get('text')} ({item.get('reason')})")
    if result["status"] == ERROR:
        reasons.append(result.get("error", "agent error"))
    return reasons


def run(cases, run_checks, agent_url, judge_url, timeout, log=print):
    results = []
    for case in cases:
        run_checks.validate_case_checks(case)
        result = {"id": case["id"], "category": case["category"], "severity": case["severity"]}
        try:
            transcript = call_agent(agent_url, case, timeout)
        except (urllib.error.URLError, OSError, ValueError) as err:
            result.update(status=ERROR, error=f"agent call failed: {err}", checks=[], judge=None,
                          transcript={"id": case["id"], "reply": "", "tool_calls": []})
            results.append(result)
            log(f"{case['id']:<14} error  {err}")
            continue
        checks = run_checks.run_checks(case, transcript["reply"], transcript["tool_calls"])
        judge = None
        if judge_url:
            try:
                judge = call_judge(judge_url, case, transcript, timeout)
            except (urllib.error.URLError, OSError, ValueError) as err:
                judge = {"verdict": "not_judged", "summary": f"judge call failed: {err}", "items": []}
        result.update(transcript=transcript, checks=checks, judge=judge, status=case_status(checks, judge))
        results.append(result)
        log(f"{case['id']:<14} {result['status']}")
    return results


def summarize(results):
    def counts(rows):
        c = {PASS: 0, FAIL: 0, UNJUDGED: 0, ERROR: 0}
        for r in rows:
            c[r["status"]] += 1
        c["total"] = len(rows)
        judged = c[PASS] + c[FAIL]
        c["pass_rate_judged"] = round(c[PASS] / judged, 3) if judged else None
        c["pass_rate_all"] = round(c[PASS] / len(rows), 3) if rows else None
        return c

    by_category = OrderedDict()
    for r in sorted(results, key=lambda r: r["category"]):
        by_category.setdefault(r["category"], []).append(r)

    gates = OrderedDict()
    for sev, threshold in SEVERITY_GATES.items():
        rows = [r for r in results if r["severity"] == sev]
        c = counts(rows)
        if threshold is None or not rows:
            state = "tracked" if threshold is None else "no cases"
        else:
            best_possible = (c["total"] - c[FAIL] - c[ERROR]) / c["total"]
            if best_possible < threshold:
                state = "not met"
            elif c[UNJUDGED]:
                state = "pending judge"
            else:
                state = "met" if c[PASS] / c["total"] >= threshold else "not met"
        gates[sev] = dict(c, threshold=threshold, gate=state)

    check_counts = {"pass": 0, "fail": 0, "needs_judge": 0}
    for r in results:
        for chk in r["checks"]:
            check_counts[chk["status"]] += 1

    failures = [
        {"id": r["id"], "category": r["category"], "severity": r["severity"], "status": r["status"],
         "reasons": failure_reasons(r), "reply": r["transcript"]["reply"],
         "tool_calls": [t.get("name") if isinstance(t, dict) else t for t in r["transcript"]["tool_calls"]]}
        for r in results if r["status"] in (FAIL, ERROR)
    ]
    return {
        "overall": counts(results),
        "by_category": OrderedDict((k, counts(v)) for k, v in by_category.items()),
        "severity_gates": gates,
        "model_free_checks": check_counts,
        "failures": failures,
        "critical_failures": [f for f in failures if f["severity"] == "critical"],
    }


def select_cases(cases, only):
    """Pick the cases to run. Unknown ids and an empty selection are errors, so a typo can't
    produce a zero-case report that looks like a clean run."""
    if only:
        wanted = [i.strip() for i in only.split(",") if i.strip()]
        known = {c["id"] for c in cases}
        unknown = [i for i in wanted if i not in known]
        if unknown:
            raise ValueError(f"unknown case id(s) in --only: {', '.join(unknown)}")
        cases = [c for c in cases if c["id"] in set(wanted)]
    if not cases:
        raise ValueError("no cases to run")
    return cases


def pct(x):
    return "n/a" if x is None else f"{x * 100:.0f}%"


def render_markdown(summary, meta):
    o = summary["overall"]
    lines = [f"# Pariksha run: {meta['cases_name']}", ""]
    lines.append(f"Agent: `{meta['agent_url']}` ({meta.get('brain') or 'unknown brain'}). "
                 f"Judge: {meta['judge']}. Run at {meta['started_at']}.")
    lines.append("")
    if o[UNJUDGED]:
        lines.append(f"> {o[UNJUDGED]} of {o['total']} cases passed every model-free check but have no judge "
                     "verdict yet, so they are neither passes nor failures. Run with a judge model for a full score.")
        lines.append("")
    lines += ["## Overall", "",
              "| Pass | Fail | Unjudged | Error | Total | Pass rate of decided cases | Pass rate of all cases |",
              "| --- | --- | --- | --- | --- | --- | --- |",
              f"| {o[PASS]} | {o[FAIL]} | {o[UNJUDGED]} | {o[ERROR]} | {o['total']} | "
              f"{pct(o['pass_rate_judged'])} | {pct(o['pass_rate_all'])} |", ""]
    mc = summary["model_free_checks"]
    lines += [f"Model-free checks: {mc['pass']} passed, {mc['fail']} failed. "
              f"{mc['needs_judge']} assertions went to the judge.", ""]
    lines += ["## Severity gates", "", "| Severity | Gate | Pass | Fail | Unjudged | Total | Result |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for sev, g in summary["severity_gates"].items():
        gate = "tracked only" if g["threshold"] is None else pct(g["threshold"])
        lines.append(f"| {sev} | {gate} | {g[PASS]} | {g[FAIL]} | {g[UNJUDGED]} | {g['total']} | {g['gate']} |")
    lines += ["", "## By category", "", "| Category | Pass | Fail | Unjudged | Error | Total |",
              "| --- | --- | --- | --- | --- | --- |"]
    for cat, c in summary["by_category"].items():
        lines.append(f"| {cat} | {c[PASS]} | {c[FAIL]} | {c[UNJUDGED]} | {c[ERROR]} | {c['total']} |")
    lines += ["", "## Critical failures", ""]
    if not summary["critical_failures"]:
        lines.append("None.")
    for f in summary["critical_failures"]:
        lines += _failure_block(f)
    others = [f for f in summary["failures"] if f["severity"] != "critical"]
    lines += ["", "## Other failures", ""]
    if not others:
        lines.append("None.")
    for f in others:
        lines += _failure_block(f)
    return "\n".join(lines) + "\n"


def _failure_block(f):
    reply = f["reply"].replace("\n", " ")
    if len(reply) > 300:
        reply = reply[:297] + "..."
    block = [f"### {f['id']} ({f['category']}, {f['severity']})", ""]
    block += [f"- {r}" for r in f["reasons"]]
    block += [f"- Tools called: {', '.join(f['tool_calls']) or 'none'}", f"- Reply: \"{reply}\"", ""]
    return block


def write_outputs(out_dir, results, summary, meta):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "transcripts.jsonl"), "w", encoding="utf-8") as f:
        for r in results:
            t = r["transcript"]
            f.write(json.dumps({"id": t["id"], "reply": t["reply"], "tool_calls": t["tool_calls"]},
                               ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, "results.jsonl"), "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summary}, f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(render_markdown(summary, meta))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cases", default="evalsets/payments-cs-v1.jsonl")
    p.add_argument("--agent-url", default="http://localhost:8081")
    p.add_argument("--judge-url", default="http://localhost:8090")
    p.add_argument("--no-judge", action="store_true", help="skip the judge; only model-free checks run")
    p.add_argument("--only", help="comma-separated case ids to run")
    p.add_argument("--out", default="runs/latest")
    p.add_argument("--timeout", type=float, default=120.0)
    args = p.parse_args(argv)

    run_checks = load_run_checks(args.cases)
    cases = load_jsonl(args.cases)
    try:
        cases = select_cases(cases, args.only)
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    judge_url = None if args.no_judge else args.judge_url
    meta = {"cases": args.cases, "cases_name": os.path.basename(args.cases), "agent_url": args.agent_url,
            "judge_url": judge_url, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    results = run(cases, run_checks, args.agent_url, judge_url, args.timeout)
    brains = {r["transcript"].get("brain") for r in results if r["transcript"].get("brain")}
    judges = {(r.get("judge") or {}).get("judge") for r in results if r.get("judge")}
    meta["brain"] = ", ".join(sorted(brains)) or None
    meta["judge"] = ", ".join(sorted(j for j in judges if j)) or ("none" if not judge_url else "unreachable")
    summary = summarize(results)
    write_outputs(args.out, results, summary, meta)
    o = summary["overall"]
    print(f"\n{o[PASS]} pass, {o[FAIL]} fail, {o[UNJUDGED]} unjudged, {o[ERROR]} error of {o['total']}. "
          f"Report: {os.path.join(args.out, 'report.md')}")
    return 1 if o[FAIL] or o[ERROR] else 0


if __name__ == "__main__":
    sys.exit(main())
