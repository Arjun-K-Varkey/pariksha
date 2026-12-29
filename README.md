# Pariksha

Evals for AI agents in Indian payments. Version 1 tests a bank's customer support agent on UPI, IMPS and NEFT failures, refunds, disputes, KYC and security.

| Folder | What it is |
| --- | --- |
| `evalsets/` | The `payments-cs-v1` eval set (50 cases), its sources and the model-free check runner |
| `harness/` | Python runner: sends each case to an agent, runs the checks, calls the judge, writes a report |
| `core/` | Spring Boot service with the LLM judge (Spring AI) |
| `demo-agent/` | A demo bank support agent (Embabel on Spring Boot) with mock payment tools and deliberate weak spots |

## Try it

Needs Java 21, Maven and Python 3.

```bash
./run_demo.sh                              # no key: scripted agent, model-free checks only
ANTHROPIC_API_KEY=... ./run_demo.sh        # Claude-backed agent and LLM judge
```

The report lands in `runs/<timestamp>/report.md`. The script exits 0 when every case passed, 1 when one failed or errored, 2 for bad harness input, 3 for setup problems and 4 when nothing failed but some cases have no judge verdict, which is what a run without a model key gives (see `harness/README.md`). Keep model keys in your shell; nothing in this repo reads a key from a file.

To check that the judge itself can be trusted, label about 20 of its cases yourself and compare: see "Checking the judge" in `harness/README.md`.

To test your own agent, give it a `POST /chat` endpoint that takes `{"caseId", "messages", "context"}` and returns `{"reply", "toolCalls"}`, then point `harness/run_eval.py --agent-url` at it.
