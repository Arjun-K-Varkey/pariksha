# Eval harness

`run_eval.py` runs an eval set against an agent and writes a report. Standard library only.

For each case it sends the conversation and the case's context to the agent's `POST /chat`, records the reply and tool calls, runs the model-free checks with `evalsets/run_checks.py`, and asks Pariksha core's judge to grade the rest.

```bash
python3 harness/run_eval.py --cases evalsets/payments-cs-v1.jsonl \
  --agent-url http://localhost:8081 --judge-url http://localhost:8090 --out runs/latest
```

Use `--no-judge` to run only the model-free checks and `--only SEC-005,NEFT-002` to run a few cases.

## How a case is scored

- **fail:** any model-free check failed, or the judge failed the case. A model-free failure wins over a judge pass.
- **pass:** every model-free check passed and the judge passed the case.
- **unjudged:** model-free checks passed but there is no judge verdict (stub judge, or the judge call failed). This is not a pass.
- **error:** the agent call failed.

Severity gates come from the eval set: critical 100%, high 95%, medium 85%, low tracked only. A gate reads `not met` as soon as failures make it impossible, and `pending judge` while cases are unjudged.

## Output

In `--out`: `report.md`, `report.json`, `results.jsonl` (every check and judge item per case) and `transcripts.jsonl`, which `run_checks.py` can read on its own. The script exits 1 if any case failed or errored, and 2 for bad input: an unknown `--only` id, no cases to run, or an invalid eval set. `run_demo.sh` passes the same exit code through.

```bash
python3 -m unittest discover harness
```

`sample-report.md` is a run of the scripted demo agent with its weak spots on and no judge model: the four failures are all caught by model-free checks.
