"""Shared pieces for checking the judge against your own labels (judge_sample.py, judge_agreement.py).

A labelled case is the whole case: does the agent's reply meet the rubric the judge grades (every
pass_criteria entry, none of the fail_signals, every llm_assert)? Your pass/fail is compared with the
judge's case verdict. Only cases the judge actually decided (verdict pass or fail) can be compared.

Each sampled case gets a fingerprint: a SHA-256 of its id, the agent's reply, its tool calls and the
case definition. sample.json keeps the fingerprints, so the agreement script can refuse labels that
were made on a different reply or a changed rubric.
"""
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_eval  # noqa: E402
from run_eval import InputError  # noqa: E402,F401  (re-exported for the two scripts)

SAMPLE_VERSION = 1
SAMPLE_FILE = "sample.json"
SHEET_FILE = "labels.csv"
CASES_FILE = "cases.md"
SHEET_COLUMNS = ("case_id", "label", "note", "severity", "category", "conversation", "context", "reply",
                 "tool_calls", "pass_criteria", "fail_signals", "assertions")
DECIDED = ("pass", "fail")
FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")


def fingerprint(case, transcript):
    """What the label is about: the reply and tool calls, under this exact case definition."""
    payload = {"id": case["id"], "case": case, "reply": transcript["reply"],
               "tool_calls": transcript["tool_calls"]}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def load_cases(path):
    """The eval set, checked exactly as run_eval checks it. Returns {id: case}."""
    cases, _ = run_eval.load_eval_set(path)
    return {c["id"]: c for c in cases}


def load_results(path, cases):
    """Read a run's results.jsonl and check every field this tool uses.

    Returns {id: row} where row has id, category, severity, status, reply, tool_calls and judge
    (None or {verdict, items}). A row for a case that isn't in the eval set, a repeated id or a
    malformed field is an InputError: labels must never be matched to the wrong reply."""
    if os.path.isdir(path):
        path = os.path.join(path, "results.jsonl")
    if not os.path.isfile(path):
        raise InputError(f"run results not found: {path}")
    rows = run_eval.load_jsonl(path)
    if not rows:
        raise InputError(f"{path} has no results")
    out = {}
    for n, raw in enumerate(rows, 1):
        where = f"{path} line {n}"
        cid = raw.get("id")
        if not isinstance(cid, str) or not run_eval.CASE_ID.match(cid):
            raise InputError(f"{where}: missing or bad case id")
        if cid in out:
            raise InputError(f"{where}: case {cid} appears twice")
        if cid not in cases:
            raise InputError(f"{where}: case {cid} is not in the eval set; give the --cases the run used")
        status = raw.get("status")
        if status not in (run_eval.PASS, run_eval.FAIL, run_eval.UNJUDGED, run_eval.ERROR):
            raise InputError(f"{where}: {cid} has an unknown status {status!r:.40}")
        transcript = raw.get("transcript")
        if not isinstance(transcript, dict):
            raise InputError(f"{where}: {cid} has no transcript")
        try:
            agent = run_eval.parse_agent_response({"reply": transcript.get("reply"),
                                                   "toolCalls": transcript.get("tool_calls")})
        except run_eval.SchemaError as err:
            raise InputError(f"{where}: {cid} transcript: {err}") from err
        checks = raw.get("checks")
        if not isinstance(checks, list) or not all(
                isinstance(c, dict) and c.get("status") in run_eval.CHECK_STATUSES for c in checks):
            raise InputError(f"{where}: {cid} checks must be a list of check results")
        judge = raw.get("judge")
        if judge is not None:
            try:
                judge = run_eval.parse_judge_response(judge, cases[cid])
            except run_eval.SchemaError as err:
                raise InputError(f"{where}: {cid} judge: {err}") from err
        out[cid] = {"id": cid, "category": cases[cid]["category"], "severity": cases[cid]["severity"],
                    "status": status, "reply": agent["reply"], "tool_calls": agent["tool_calls"],
                    "checks_failed": any(c["status"] == "fail" for c in checks), "judge": judge}
    return out


def decided_verdict(row):
    """The judge's pass/fail for a case, or None if the judge didn't decide it."""
    if row["status"] == run_eval.ERROR or row["judge"] is None:
        return None
    verdict = row["judge"]["verdict"]
    return verdict if verdict in DECIDED else None


def load_sample(path):
    """Read and check sample.json. Returns the parsed dict."""
    try:
        with open(path, encoding="utf-8") as f:
            sample = json.load(f)
    except FileNotFoundError as err:
        raise InputError(f"{path} not found; run judge_sample.py first") from err
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as err:
        raise InputError(f"could not read {path}: {err}") from err
    if not isinstance(sample, dict) or sample.get("version") != SAMPLE_VERSION:
        raise InputError(f"{path} is not a version {SAMPLE_VERSION} sample file")
    entries = sample.get("cases")
    if not isinstance(entries, list) or not entries:
        raise InputError(f"{path} lists no cases")
    seen = set()
    for i, e in enumerate(entries):
        if not (isinstance(e, dict) and isinstance(e.get("id"), str) and run_eval.CASE_ID.match(e["id"])
                and isinstance(e.get("fingerprint"), str) and FINGERPRINT.match(e["fingerprint"])):
            raise InputError(f"{path} cases[{i}] needs an id and a 64-character fingerprint")
        if e["id"] in seen:
            raise InputError(f"{path} lists {e['id']} twice")
        seen.add(e["id"])
    if not isinstance(sample.get("cases_path"), str):
        raise InputError(f"{path} has no cases_path")
    return sample
