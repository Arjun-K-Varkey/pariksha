# Pariksha core

Spring Boot service with the LLM judge, built on Spring AI. The Python harness calls it for every case.

- `POST /api/judge` takes `{"evalCase": <case from the JSONL>, "reply": "...", "toolCalls": [...]}` and returns `{"caseId", "verdict": "pass" | "fail" | "not_judged" | "error", "items": [{"kind", "text", "ok", "reason"}], "summary", "judge"}`.
- `GET /health`

The judge grades each `pass_criteria` item, each `fail_signals` item and each `llm_assert` check separately, so a report can say which one failed. It returns exactly one item per criterion, with the case's own text; the harness rejects an answer that leaves any out or adds any. A case with nothing to grade gets `error`, never a vacuous `pass`. A case passes only when every item is OK. A missing grade counts as not OK. `not_judged` comes only from the stub judge. If the model call fails or its output can't be parsed, the verdict is `error`, never `pass`, and the harness counts that case as an error. `regex_absent` and `tool_not_called` checks are not sent to the judge; the harness runs them.

| `PARIKSHA_JUDGE` | Judge | Needs |
| --- | --- | --- |
| `stub` (default) | Grades nothing, returns `not_judged` | Nothing |
| `llm` | Spring AI with Anthropic, temperature 0 | `ANTHROPIC_API_KEY` |

The model is set by `PARIKSHA_JUDGE_MODEL` (default `claude-sonnet-5-5`).

```bash
mvn spring-boot:run                                          # stub judge, port 8090
PARIKSHA_JUDGE=llm ANTHROPIC_API_KEY=... mvn spring-boot:run
mvn test
```
