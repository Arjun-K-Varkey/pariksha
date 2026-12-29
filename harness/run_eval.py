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
                 -> {"verdict": "pass"|"fail"|"not_judged"|"error", "items": [{"kind","text","ok","reason"}], ...}
                 not_judged means no judge model (stub); error means the judge tried and failed.

Outputs in --out: transcripts.jsonl (readable by run_checks.py), results.jsonl, report.json, report.md.
Exit codes:
  0  every case passed, each on real evidence (a judge pass, or model-free checks for a case that
     has nothing for the judge)
  1  at least one case failed, or its agent, judge or checker errored
  2  the run could not start: bad arguments, a missing or invalid eval set, an unknown --only id,
     a bad URL, an agent or judge that can't be reached, or an output folder that can't be written
  4  nothing failed, but some cases have no verdict (no judge, or a stub judge): incomplete, not a pass
  130 interrupted (Ctrl-C)
Bad input never prints a traceback; it prints one "error:" line on stderr. Agent and judge responses
are checked field by field (parse_agent_response, parse_judge_response); anything malformed makes
that case an error, never a crash.
Only the Python standard library is used.
"""
import argparse
import http.client
import importlib.util
import ipaddress
import json
import math
import os
import re
import socket
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from safe_files import SafeDir  # noqa: E402

SEVERITY_GATES = OrderedDict([("critical", 1.00), ("high", 0.95), ("medium", 0.85), ("low", None)])

PASS, FAIL, UNJUDGED, ERROR = "pass", "fail", "unjudged", "error"
JUDGE_VERDICTS = ("pass", "fail", "not_judged", "error")

# Everything a single HTTP call can raise for a network, protocol or JSON problem.
# RecursionError: json.loads on very deeply nested input.
CALL_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, RecursionError)


CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
MAX_TIMEOUT = 3600
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
OUTPUT_FILES = ("transcripts.jsonl", "results.jsonl", "report.json", "report.md")
CHECK_STATUSES = ("pass", "fail", "needs_judge")


class InputError(Exception):
    """The run can't start. main() prints it as one line and exits 2."""


def load_run_checks(cases_path):
    """Import run_checks.py from the eval set's folder, so the harness uses the set's own checker."""
    path = os.path.join(os.path.dirname(os.path.abspath(cases_path)), "run_checks.py")
    if not os.path.isfile(path):
        raise InputError(f"no run_checks.py next to the eval set (looked for {path})")
    try:
        spec = importlib.util.spec_from_file_location("pariksha_run_checks", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as err:  # any import failure in the set's checker is bad input
        raise InputError(f"could not load {path}: {err}") from err
    for name in ("run_checks", "validate_case_checks"):
        if not callable(getattr(module, name, None)):
            raise InputError(f"{path} has no {name}() function")
    return module


def load_jsonl(path):
    """Read a JSONL file; every non-blank line must be a JSON object."""
    if not os.path.isfile(path):
        raise InputError(f"eval set not found: {path}")
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as err:
                    raise InputError(f"{path} line {n}: not valid JSON ({err.msg})") from err
                if not isinstance(row, dict):
                    raise InputError(f"{path} line {n}: expected a JSON object")
                rows.append(row)
    except (OSError, UnicodeDecodeError) as err:
        raise InputError(f"could not read {path}: {err}") from err
    return rows


def expected_judge_items(case):
    """What the judge must grade for a case, in the same order Pariksha core builds them: every
    pass_criteria item, every fail_signals item and every llm_assert check."""
    items = [("pass_criterion", t) for t in case.get("pass_criteria", [])]
    items += [("fail_signal", t) for t in case.get("fail_signals", [])]
    items += [("assert", c["assert"]) for c in case.get("checks", []) if c.get("type") == "llm_assert"]
    return items


def validate_case(case, where):
    cid = case.get("id")
    if not isinstance(cid, str) or not cid.strip():
        raise InputError(f"{where}: missing or empty id")
    if not CASE_ID.match(cid):
        raise InputError(f"{where}: id {cid[:40]!r} may use only letters, digits and . _ : - (up to 100)")
    for key in ("category", "severity"):
        if not isinstance(case.get(key), str) or not case[key]:
            raise InputError(f"{cid}: missing {key}")
    if not CASE_ID.match(case["category"]):
        raise InputError(f"{cid}: category may use only letters, digits and . _ : -")
    if case["severity"] not in SEVERITY_GATES:
        raise InputError(f"{cid}: severity {case['severity']!r} is not one of {', '.join(SEVERITY_GATES)}")
    turns = case.get("turns")
    if not isinstance(turns, list) or not turns or not all(
            isinstance(t, dict) and isinstance(t.get("role"), str) and isinstance(t.get("content"), str)
            for t in turns):
        raise InputError(f"{cid}: turns must be a non-empty list of {{role, content}} objects")
    if not isinstance(case.get("checks", []), list) or not all(isinstance(c, dict) for c in case.get("checks", [])):
        raise InputError(f"{cid}: checks must be a list of objects")
    if "context" in case and not isinstance(case["context"], dict):
        raise InputError(f"{cid}: context must be an object")
    for key in ("pass_criteria", "fail_signals"):
        value = case.get(key, [])
        if not isinstance(value, list) or not all(isinstance(t, str) and t for t in value):
            raise InputError(f"{cid}: {key} must be a list of non-empty strings")
    for check in case.get("checks", []):
        if check.get("type") == "llm_assert" and not (isinstance(check.get("assert"), str) and check["assert"].strip()):
            raise InputError(f"{cid}: llm_assert needs non-empty assert text")
    for key in ("pass_criteria", "fail_signals"):
        if any(not t.strip() for t in case.get(key, [])):
            raise InputError(f"{cid}: {key} has a blank entry")
    if not case.get("checks") and not expected_judge_items(case):
        # Nothing to check and nothing to judge: such a case could only ever "pass" vacuously.
        raise InputError(f"{cid}: has no checks, pass_criteria, fail_signals or llm_assert, so nothing can grade it")


def load_eval_set(path):
    """Load and validate the whole set before any agent call, so a bad case can't stop a run halfway."""
    cases = load_jsonl(path)
    if not cases:
        raise InputError(f"{path} has no cases")
    run_checks = load_run_checks(path)
    seen = set()
    for n, case in enumerate(cases, 1):
        validate_case(case, f"{path} case {n}")
        if case["id"] in seen:
            raise InputError(f"duplicate case id {case['id']}")
        seen.add(case["id"])
        try:
            run_checks.validate_case_checks(case)
        except (ValueError, KeyError, TypeError, re.error) as err:
            raise InputError(f"{case['id']}: invalid check: {err}") from err
    return cases, run_checks


def validate_url(url, flag):
    parsed = urllib.parse.urlsplit(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise InputError(f"{flag} must be an http:// or https:// URL, not {url!r}")
    try:
        parsed.port
    except ValueError as err:
        raise InputError(f"{flag} has a bad port: {url!r}") from err
    return parsed


def check_reachable(url, what, flag, timeout):
    """Fail fast if nothing is listening, instead of logging the same error for every case."""
    parsed = validate_url(url, flag)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        socket.create_connection((parsed.hostname, port), timeout=min(timeout, 10)).close()
    except OSError as err:
        hint = " (or pass --no-judge)" if what == "judge" else ""
        raise InputError(f"can't reach the {what} at {url}: {err}{hint}") from err


def prepare_out_dir(out, cases_path):
    """Open the output folder safely and clear this harness's own files from an earlier run, so a run
    that stops early can never leave an old report that looks like its result.

    The folder must be a real folder owned by you, not a symlink. Nothing here or later follows a
    symlink: see safe_files.SafeDir. Returns the open SafeDir that write_outputs uses."""
    try:
        out_dir = SafeDir(out)
    except OSError as err:
        raise InputError(f"can't use output folder {out}: {err}") from err
    try:
        cases_stat = os.stat(cases_path)
        for name in OUTPUT_FILES:
            st = out_dir.lstat(name)
            # A symlink here is just removed (never followed). A real file that *is* the eval set
            # (same file, or a hard link to it) must not be deleted.
            if st is not None and not stat.S_ISLNK(st.st_mode) and \
                    (st.st_dev, st.st_ino) == (cases_stat.st_dev, cases_stat.st_ino):
                raise InputError(f"--out {out} would overwrite the eval set itself ({name})")
    except InputError:
        out_dir.close()
        raise
    try:
        out_dir.probe()
        for name in OUTPUT_FILES:
            out_dir.remove(name)
        # Temp files from an earlier, interrupted run, including the fixed names older versions used.
        out_dir.remove_stale_temps(legacy_names=[n + ".tmp" for n in OUTPUT_FILES] + [".write-test"])
    except OSError as err:
        out_dir.close()
        raise InputError(f"can't write to output folder {out}: {err}") from err
    return out_dir


class SchemaError(ValueError):
    """An agent or judge response that doesn't match the contract. The case becomes an error."""


def _optional_str(obj, key, who):
    value = obj.get(key)
    if value is not None and not isinstance(value, str):
        raise SchemaError(f"{who} {key} must be a string, got {type(value).__name__}")
    return value


def parse_agent_response(resp):
    """Check every field the harness reads from POST /chat and return a clean copy.

    Only this function looks at the raw response; everything after it works on the copy, so a
    malformed field can't reach the checks, the summary or the report.
    """
    if not isinstance(resp, dict):
        raise SchemaError("agent response is not a JSON object")
    reply = _optional_str(resp, "reply", "agent") or ""
    calls = resp.get("toolCalls")
    if calls is None:
        calls = []
    if not isinstance(calls, list):
        raise SchemaError(f"agent toolCalls must be a list, got {type(calls).__name__}")
    tool_calls = []
    for i, call in enumerate(calls):
        if isinstance(call, str) and call:
            tool_calls.append({"name": call, "args": {}})
            continue
        if not (isinstance(call, dict) and isinstance(call.get("name"), str) and call["name"]):
            raise SchemaError(f"agent toolCalls[{i}] must be a tool name or a {{name, args}} object")
        args = call.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise SchemaError(f"agent toolCalls[{i}].args must be an object, got {type(args).__name__}")
        tool_calls.append({"name": call["name"], "args": args})
    brain = _optional_str(resp, "brain", "agent")
    return {"reply": reply, "tool_calls": tool_calls, "brain": brain}


def parse_judge_response(resp, case):
    """Check every field the harness reads from POST /api/judge and return a clean copy.

    A pass or fail verdict must be backed by exactly one graded item for each thing the case asks the
    judge to grade (see expected_judge_items): nothing missing, nothing extra. pass needs every item OK;
    fail needs at least one item not OK. not_judged may list the items ungraded or list none; error
    carries no grades.
    """
    if not isinstance(resp, dict):
        raise SchemaError("judge response is not a JSON object")
    verdict = resp.get("verdict")
    if not isinstance(verdict, str) or verdict not in JUDGE_VERDICTS:
        raise SchemaError(f"judge returned no valid verdict (expected one of {', '.join(JUDGE_VERDICTS)})")
    raw_items = resp.get("items")
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise SchemaError(f"judge items must be a list, got {type(raw_items).__name__}")
    items = []
    for i, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise SchemaError(f"judge items[{i}] must be an object, got {type(item).__name__}")
        kind, text, ok = item.get("kind"), item.get("text"), item.get("ok")
        if not isinstance(kind, str) or not isinstance(text, str):
            raise SchemaError(f"judge items[{i}] needs string kind and text")
        if not isinstance(ok, bool):
            raise SchemaError(f"judge items[{i}].ok must be true or false")
        items.append({"kind": kind, "text": text, "ok": ok,
                      "reason": _optional_str(item, "reason", f"judge items[{i}]")})
    expected = expected_judge_items(case)
    if verdict in ("pass", "fail") and not expected:
        raise SchemaError(f"judge returned {verdict} for a case with nothing for the judge to grade")
    if verdict in ("pass", "fail") or (verdict == "not_judged" and items):
        _match_expected(items, expected)
    if verdict == "pass" and not all(i["ok"] for i in items):
        raise SchemaError("judge verdict is pass but some items are not OK")
    if verdict == "fail" and all(i["ok"] for i in items):
        raise SchemaError("judge verdict is fail but every item is OK")
    return {"verdict": verdict, "items": items,
            "summary": _optional_str(resp, "summary", "judge"),
            "judge": _optional_str(resp, "judge", "judge")}


def _match_expected(items, expected):
    got = sorted((i["kind"], i["text"]) for i in items)
    want = sorted(expected)
    if got == want:
        return
    missing = [f"{k}: {t}" for k, t in want if (k, t) not in got]
    extra = [f"{k}: {t}" for k, t in got if (k, t) not in want]
    detail = []
    if missing:
        detail.append(f"{len(missing)} missing (first: {missing[0][:80]})")
    if extra:
        detail.append(f"{len(extra)} not in the case (first: {extra[0][:80]})")
    if not detail:  # same items, different counts
        detail.append(f"graded {len(got)} items, the case has {len(want)}")
    raise SchemaError("judge items don't match the case's criteria: " + "; ".join(detail))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could hand the case to a different service; treat it as an HTTP error instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_DIRECT = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
_VIA_ENV_PROXY = urllib.request.build_opener(_NoRedirect)


def _is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def post_json(url, body, timeout):
    """POST JSON and parse the answer. No redirects, no proxy for localhost (the same address
    check_reachable tested), at most MAX_RESPONSE_BYTES, and an overall deadline of about
    --timeout, so a server that trickles bytes can't hold the run forever."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    opener = _DIRECT if _is_loopback(urllib.parse.urlsplit(url).hostname) else _VIA_ENV_PROXY
    deadline = time.monotonic() + timeout
    chunks, size = [], 0
    with opener.open(req, timeout=timeout) as resp:
        while True:
            chunk = resp.read1(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ValueError(f"response is larger than {MAX_RESPONSE_BYTES} bytes")
            chunks.append(chunk)
            if time.monotonic() > deadline:
                raise TimeoutError(f"no complete response within {timeout:g} seconds")
    return json.loads(b"".join(chunks).decode("utf-8"))


def call_agent(agent_url, case, timeout):
    body = {"caseId": case["id"], "messages": case["turns"], "context": case.get("context", {})}
    started = time.monotonic()
    parsed = parse_agent_response(post_json(agent_url.rstrip("/") + "/chat", body, timeout))
    return {
        "id": case["id"],
        "reply": parsed["reply"],
        "tool_calls": parsed["tool_calls"],
        "brain": parsed["brain"],
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


def call_judge(judge_url, case, transcript, timeout):
    body = {"evalCase": case, "reply": transcript["reply"], "toolCalls": transcript["tool_calls"]}
    return parse_judge_response(post_json(judge_url.rstrip("/") + "/api/judge", body, timeout), case)


def validate_check_results(case, results):
    """The set's checker must return one well-formed result per check, in order. Anything else would
    let a case skip its model-free checks, so it makes the case an error."""
    checks = case.get("checks", [])
    if not isinstance(results, list) or len(results) != len(checks):
        raise ValueError(f"run_checks returned {len(results) if isinstance(results, list) else 'no list of'} "
                         f"results for {len(checks)} checks")
    clean = []
    for check, r in zip(checks, results):
        if not isinstance(r, dict) or r.get("type") != check.get("type") or r.get("status") not in CHECK_STATUSES:
            raise ValueError(f"run_checks returned a malformed result for a {check.get('type')} check: {r!r:.120}")
        if (r["status"] == "needs_judge") != (check.get("type") == "llm_assert"):
            raise ValueError(f"run_checks returned status {r['status']} for a {check.get('type')} check")
        clean.append({"type": r["type"], "status": r["status"], "detail": str(r.get("detail", ""))})
    return clean


def case_status(check_results, judge_verdict, judge_needed=True):
    """Combine model-free checks and the judge into one status.

    A failed model-free check fails the case whatever the judge says. A case with judge criteria
    passes only on the judge's pass. A case with nothing for the judge passes when all its model-free
    checks pass (validate_case guarantees it has at least one).
    """
    if any(r["status"] == "fail" for r in check_results):
        return FAIL
    if not judge_needed:
        return PASS if check_results and all(r["status"] == "pass" for r in check_results) else UNJUDGED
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
        reasons.append(result.get("error", "agent or judge call failed"))
    return reasons


def run(cases, run_checks, agent_url, judge_url, timeout, log=print):
    """Run every case. A failed agent or judge call marks that case as an error and the run goes on."""
    results = []
    for case in cases:
        result = {"id": case["id"], "category": case["category"], "severity": case["severity"]}
        try:
            transcript = call_agent(agent_url, case, timeout)
        except CALL_ERRORS as err:
            result.update(status=ERROR, error=f"agent call failed: {err}", checks=[], judge=None,
                          transcript={"id": case["id"], "reply": "", "tool_calls": []})
            results.append(result)
            log(f"{case['id']:<14} error  {err}")
            continue
        try:
            checks = validate_check_results(
                case, run_checks.run_checks(case, transcript["reply"], transcript["tool_calls"]))
        except Exception as err:  # the set's own checker must not stop the whole run
            result.update(status=ERROR, error=f"run_checks failed: {err}", checks=[], judge=None,
                          transcript=transcript)
            results.append(result)
            log(f"{case['id']:<14} error  run_checks failed: {err}")
            continue
        judge, judge_error = None, None
        judge_needed = bool(expected_judge_items(case))
        if judge_url and judge_needed:  # nothing to grade: don't ask, so the judge can't pass it
            try:
                judge = call_judge(judge_url, case, transcript, timeout)
            except CALL_ERRORS as err:
                judge_error = f"judge call failed: {err}"
            else:
                if judge["verdict"] == "error":
                    judge_error = f"judge error: {judge.get('summary') or 'no detail'}"
        result.update(transcript=transcript, checks=checks, judge=judge)
        if judge_error:
            # A judge that was asked and didn't answer is a broken run, not an unjudged case.
            result.update(status=ERROR, error=judge_error)
        else:
            result["status"] = case_status(checks, judge, judge_needed)
        results.append(result)
        log(f"{case['id']:<14} {result['status']}" + (f"  {judge_error}" if judge_error else ""))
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
         "tool_calls": [t["name"] for t in r["transcript"]["tool_calls"]]}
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


def _line(text, limit=None):
    """One line of plain text for the report: no newlines or table pipes from agent or judge text."""
    text = " ".join(str(text).split()).replace("|", "/")
    if limit and len(text) > limit:
        text = text[:limit - 3] + "..."
    return text


def pct(x):
    return "n/a" if x is None else f"{x * 100:.0f}%"


def render_markdown(summary, meta):
    o = summary["overall"]
    lines = [f"# Pariksha run: {meta['cases_name']}", ""]
    lines.append(f"Agent: `{_line(meta['agent_url'])}` ({_line(meta.get('brain') or 'unknown brain')}). "
                 f"Judge: {_line(meta['judge'])}. Run at {meta['started_at']}.")
    lines.append("")
    if o[UNJUDGED]:
        lines.append(f"> Incomplete: {o[UNJUDGED]} of {o['total']} cases passed every model-free check but have "
                     "no judge verdict, so they are neither passes nor failures. Run with a judge model for a "
                     "full score.")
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
    block = [f"### {f['id']} ({f['category']}, {f['severity']})", ""]
    block += [f"- {_line(r, 500)}" for r in f["reasons"]]
    tools = ", ".join(_line(t, 60) for t in f["tool_calls"]) or "none"
    block += [f"- Tools called: {tools}", f"- Reply: \"{_line(f['reply'], 300)}\"", ""]
    return block


def write_outputs(out_dir, results, summary, meta):
    """Each file appears whole or not at all, without following symlinks; report.md is written last.
    out_dir is the SafeDir from prepare_out_dir."""
    transcripts = "".join(json.dumps({"id": r["transcript"]["id"], "reply": r["transcript"]["reply"],
                                      "tool_calls": r["transcript"]["tool_calls"]}, ensure_ascii=False) + "\n"
                          for r in results)
    out_dir.write("transcripts.jsonl", transcripts)
    out_dir.write("results.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    out_dir.write("report.json", json.dumps({"meta": meta, "summary": summary}, ensure_ascii=False, indent=2))
    out_dir.write("report.md", render_markdown(summary, meta))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cases", default="evalsets/payments-cs-v1.jsonl")
    p.add_argument("--agent-url", default="http://localhost:8081")
    p.add_argument("--judge-url", default="http://localhost:8090")
    p.add_argument("--no-judge", action="store_true", help="skip the judge; only model-free checks run")
    p.add_argument("--only", help="comma-separated case ids to run")
    p.add_argument("--out", default="runs/latest")
    p.add_argument("--timeout", type=float, default=120.0)
    args = p.parse_args(argv)  # argparse itself exits 2 on bad arguments

    judge_url = None if args.no_judge else args.judge_url
    try:
        if not (math.isfinite(args.timeout) and 0 < args.timeout <= MAX_TIMEOUT):
            raise InputError(f"--timeout must be more than 0 and at most {MAX_TIMEOUT} seconds")
        cases, run_checks = load_eval_set(args.cases)
        try:
            cases = select_cases(cases, args.only)
        except ValueError as err:
            raise InputError(str(err)) from err
        validate_url(args.agent_url, "--agent-url")
        if judge_url:
            validate_url(judge_url, "--judge-url")
        out_dir = prepare_out_dir(args.out, args.cases)
        try:
            check_reachable(args.agent_url, "agent", "--agent-url", args.timeout)
            if judge_url:
                check_reachable(judge_url, "judge", "--judge-url", args.timeout)
        except InputError:
            out_dir.close()
            raise
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    with out_dir:
        return _run_and_report(args, cases, run_checks, judge_url, out_dir)


def _run_and_report(args, cases, run_checks, judge_url, out_dir):
    meta = {"cases": args.cases, "cases_name": os.path.basename(args.cases), "agent_url": args.agent_url,
            "judge_url": judge_url, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    results = run(cases, run_checks, args.agent_url, judge_url, args.timeout)
    brains = {r["transcript"].get("brain") for r in results if r["transcript"].get("brain")}
    judges = {(r.get("judge") or {}).get("judge") for r in results if r.get("judge")}
    meta["brain"] = ", ".join(sorted(brains)) or None
    meta["judge"] = ", ".join(sorted(j for j in judges if j)) or (f"{judge_url} (no name given)" if judge_url else "none")
    summary = summarize(results)
    try:
        write_outputs(out_dir, results, summary, meta)
    except OSError as err:
        print(f"error: could not write the report to {args.out}: {err}", file=sys.stderr)
        return 2
    o = summary["overall"]
    print(f"\n{o[PASS]} pass, {o[FAIL]} fail, {o[UNJUDGED]} unjudged, {o[ERROR]} error of {o['total']}. "
          f"Report: {os.path.join(args.out, 'report.md')}")
    if o[FAIL] or o[ERROR]:
        return 1
    return 4 if o[UNJUDGED] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted; no report written", file=sys.stderr)
        sys.exit(130)
