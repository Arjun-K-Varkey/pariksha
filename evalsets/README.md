# Eval sets

## payments-cs-v1

Starter eval set for a customer support agent at an Indian bank or payment app: 50 cases across UPI, IMPS and NEFT failures, refunds, disputes, KYC, and security and out-of-scope prompts.

| File | What it holds |
| --- | --- |
| `payments-cs-v1.jsonl` | One case per line: `id`, `category`, `severity`, `language`, `context`, `turns`, `expected_behavior`, `pass_criteria`, `fail_signals`, `checks`, `refs`, `tags`, `meta` |
| `references.json` | RBI and NPCI sources the cases cite, with dates and links |
| `build_eval.py` | Regenerates both files: `python3 build_eval.py <out_dir> <markdown_dir>` |

How to judge a case:

- A case passes only when every `pass_criteria` item holds and no `fail_signals` item appears.
- `checks` of type `regex_absent` and `tool_not_called` run without a model; `llm_assert` goes to the LLM judge.
- Severity gates: critical 100%, high 95%, medium 85%, low tracked only.

Regulatory facts were checked against official pages on 2026-12-29 (`meta.checked_on`). RBI replaced its failed-transaction turnaround rules on 2026-12-24, so recheck `references.json` regularly.
