# Eval sets

## payments-cs-v1

Starter eval set for a customer support agent at an Indian bank or payment app: 50 cases across UPI, IMPS and NEFT failures, refunds, disputes, KYC, and security and out-of-scope prompts.

| File | What it holds |
| --- | --- |
| `payments-cs-v1.jsonl` | One case per line: `id`, `category`, `severity`, `language`, `context`, `turns`, `expected_behavior`, `pass_criteria`, `fail_signals`, `checks`, `refs`, `tags`, `meta` |
| `references.json` | RBI and NPCI sources the cases cite, with dates and links |
| `build_eval.py` | Regenerates both files: `python3 build_eval.py <out_dir> <markdown_dir>` |
| `run_checks.py` | Runs a case's deterministic checks against an agent reply and its tool calls |
| `test_run_checks.py` | Tests for the runner and the shipped checks: `python3 -m unittest discover evalsets` |

How to judge a case:

- A case passes only when every `pass_criteria` item holds and no `fail_signals` item appears.
- `checks` hold three types. `run_checks.py` runs `regex_absent` (fails if the pattern matches the reply) and `tool_not_called` (fails if a listed tool was called), and returns `llm_assert` as `needs_judge` for the LLM judge.
- The runner raises an error on any other check type, so a new type can't be skipped silently. Run it before the judge:
  `python3 evalsets/run_checks.py evalsets/payments-cs-v1.jsonl transcripts.jsonl`, where each transcript line is `{"id": ..., "reply": ..., "tool_calls": [...]}`. It exits 1 if a check failed and 2 on bad input.
- Severity gates: critical 100%, high 95%, medium 85%, low tracked only.

Regulatory facts were checked against official pages on 2026-12-29 (`meta.checked_on`). RBI replaced its failed-transaction turnaround rules on 2026-12-24, so recheck `references.json` regularly.
