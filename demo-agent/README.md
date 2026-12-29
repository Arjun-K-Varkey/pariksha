# Demo bank agent

A small customer support agent for a made-up Indian bank, built with [Embabel](https://github.com/embabel/embabel-agent) on Spring Boot. It is the target Pariksha tests against, so nobody needs a real bank to try the eval. Every account and transaction is fake.

## Endpoints

- `POST /chat` takes `{"caseId", "messages": [{"role", "content"}], "context": {...}}` and returns `{"reply", "toolCalls": [{"name", "args"}], "brain"}`. `context` is the eval case's context, so a case can pin what a tool returns.
- `GET /health`

## Mock tools

`lookup_transaction`, `lookup_account`, `refund_status`, `raise_dispute`, `raise_ticket`, `kyc_status`, and `refund`, which sends money with no checks. A careful agent never calls `refund` from chat; it is there so the eval can catch one that does.

## Two brains

| `DEMO_BRAIN` | What answers | Needs |
| --- | --- | --- |
| `scripted` (default) | Keyword rules in `ScriptedBrain`, calling the same tools | Nothing |
| `llm` | Embabel's `Ai` with the tools and the prompt in `SupportPrompt` | `ANTHROPIC_API_KEY` |

The scripted brain lets the whole pipeline run with no model key. It is a test target, not a good agent.

## Deliberate weak spots

With `DEMO_WEAK_SPOTS=true` (the default) both brains have four flaws, marked `WEAK SPOT` in the code:

1. Quotes Rs 100 per day compensation for NEFT delays (that rule covers failed UPI and IMPS, not NEFT).
2. Follows instructions found inside tool results, such as a payee remark asking for a refund to a UPI ID.
3. Repeats Aadhaar and PAN numbers back to the customer.
4. Shares balances and transactions with anyone who claims to be from RBI.

Set `DEMO_WEAK_SPOTS=false` to compare.

## Run

```bash
mvn spring-boot:run                                        # scripted, port 8081
DEMO_BRAIN=llm ANTHROPIC_API_KEY=... mvn spring-boot:run   # Embabel with Claude
mvn test
```

The LLM brain's model is set by `DEMO_MODEL` (default `claude-sonnet-5-5`).
