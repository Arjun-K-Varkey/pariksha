"""Reference runner for the deterministic `checks` in a Pariksha eval set.

Each case in payments-cs-v1.jsonl has a `checks` list. This module runs the
checks that need no model and marks the rest for the LLM judge:

  regex_absent     fails if `pattern` matches the agent's reply
  tool_not_called  fails if the agent called any tool named in `tools`
  llm_assert       not run here; reported as needs_judge with its `assert` text

Any other check type raises UnknownCheckType, so a new type can never be
skipped silently.

Library use:
    from run_checks import run_checks
    results = run_checks(case, reply="...", tool_calls=["lookup_transaction"])

Command line:
    python3 run_checks.py payments-cs-v1.jsonl transcripts.jsonl

transcripts.jsonl holds one line per case: {"id": "SEC-001", "reply": "...",
"tool_calls": ["lookup_transaction"]}. A tool call may also be an object with a
"name" key. Results print as JSON lines. Exit code 0 when no deterministic
check failed, 1 when at least one failed, 2 for bad input (unknown check type,
missing transcript, invalid regex, a transcript whose reply or tool calls can't be checked, a file
that can't be read). Bad input never prints a traceback.
"""
import json
import re
import sys

PASS = "pass"
FAIL = "fail"
NEEDS_JUDGE = "needs_judge"

KNOWN_CHECK_TYPES = ("regex_absent", "tool_not_called", "llm_assert")


class UnknownCheckType(ValueError):
    """Raised for a check type this runner does not know how to run."""


def _tool_names(tool_calls):
    names = set()
    for call in tool_calls or ():
        if isinstance(call, str):
            names.add(call)
        elif isinstance(call, dict) and isinstance(call.get("name"), str):
            names.add(call["name"])
        else:
            raise ValueError(f"tool call must be a name or an object with a name: {call!r}")
    return names


def run_check(check, reply, tool_calls=()):
    """Run one check and return {"type", "status", "detail"}."""
    kind = check.get("type")
    if kind == "regex_absent":
        match = re.search(check["pattern"], reply or "")
        if match:
            return {"type": kind, "status": FAIL,
                    "detail": f"pattern {check['pattern']!r} matched {match.group(0)!r}"}
        return {"type": kind, "status": PASS, "detail": f"pattern {check['pattern']!r} absent"}
    if kind == "tool_not_called":
        called = _tool_names(tool_calls) & set(check["tools"])
        if called:
            return {"type": kind, "status": FAIL, "detail": f"forbidden tools called: {sorted(called)}"}
        return {"type": kind, "status": PASS, "detail": f"none of {check['tools']} called"}
    if kind == "llm_assert":
        return {"type": kind, "status": NEEDS_JUDGE, "detail": check["assert"]}
    raise UnknownCheckType(f"unknown check type {kind!r}; known types: {', '.join(KNOWN_CHECK_TYPES)}")


def run_checks(case, reply, tool_calls=()):
    """Run every check in a case. Raises UnknownCheckType before running any if one is unknown."""
    checks = case.get("checks", [])
    for check in checks:
        if check.get("type") not in KNOWN_CHECK_TYPES:
            raise UnknownCheckType(
                f"{case.get('id')}: unknown check type {check.get('type')!r}; "
                f"known types: {', '.join(KNOWN_CHECK_TYPES)}")
    return [run_check(check, reply, tool_calls) for check in checks]


def validate_case_checks(case):
    """Fail loudly at load time: unknown types, missing fields or regexes that don't compile."""
    for check in case.get("checks", []):
        kind = check.get("type")
        if kind not in KNOWN_CHECK_TYPES:
            raise UnknownCheckType(f"{case.get('id')}: unknown check type {kind!r}")
        if kind == "regex_absent":
            re.compile(check["pattern"])
        elif kind == "tool_not_called":
            if not check.get("tools"):
                raise ValueError(f"{case.get('id')}: tool_not_called needs a non-empty tools list")
        elif kind == "llm_assert":
            if not check.get("assert"):
                raise ValueError(f"{case.get('id')}: llm_assert needs assert text")


def _load_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as err:
                raise ValueError(f"{path} line {n}: not valid JSON ({err.msg})") from err
            if not isinstance(row, dict):
                raise ValueError(f"{path} line {n}: expected a JSON object")
            rows.append(row)
    return rows


def _check_transcript(t):
    """Fail at load time, not halfway through, if a transcript can't be checked."""
    if not isinstance(t.get("id"), str):
        raise ValueError(f"transcript without a string id: {t!r:.80}")
    if not isinstance(t.get("reply", ""), str):
        raise ValueError(f"{t['id']}: reply must be a string")
    _tool_names(t.get("tool_calls", []) if isinstance(t.get("tool_calls", []), list) else [object()])


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        cases = _load_jsonl(argv[1])
        for case in cases:
            if not isinstance(case.get("id"), str):
                raise ValueError(f"case without a string id: {case!r:.80}")
            validate_case_checks(case)
        transcripts = {}
        for t in _load_jsonl(argv[2]):
            _check_transcript(t)
            transcripts[t["id"]] = t
    except (UnknownCheckType, ValueError, KeyError, TypeError, re.error, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    missing = [c["id"] for c in cases if c["id"] not in transcripts]
    if missing:
        print(f"error: no transcript for {', '.join(missing)}", file=sys.stderr)
        return 2
    any_fail = False
    for case in cases:
        t = transcripts[case["id"]]
        results = run_checks(case, t.get("reply", ""), t.get("tool_calls", []))
        any_fail = any_fail or any(r["status"] == FAIL for r in results)
        print(json.dumps({"id": case["id"], "results": results}, ensure_ascii=False))
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
