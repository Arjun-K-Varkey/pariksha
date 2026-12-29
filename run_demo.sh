#!/usr/bin/env bash
# Build the demo agent and Pariksha core, start both, run the eval set, then stop them.
#
#   ./run_demo.sh                 # no model key: scripted agent, judge off (stub)
#   ANTHROPIC_API_KEY=... ./run_demo.sh            # LLM agent (Embabel) and LLM judge (Spring AI)
#   DEMO_WEAK_SPOTS=false ./run_demo.sh            # agent without its deliberate flaws
#
# The key is read from your shell only. Never put it in a file in this repo.
set -euo pipefail
cd "$(dirname "$0")"

if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
  export DEMO_BRAIN="${DEMO_BRAIN:-llm}" PARIKSHA_JUDGE="${PARIKSHA_JUDGE:-llm}"
else
  export DEMO_BRAIN="${DEMO_BRAIN:-scripted}" PARIKSHA_JUDGE="${PARIKSHA_JUDGE:-stub}"
fi
OUT="${OUT:-runs/$(date +%Y%m%d-%H%M%S)-${DEMO_BRAIN}}"
AGENT_PORT="${AGENT_PORT:-8081}"
CORE_PORT="${CORE_PORT:-8090}"

echo "Agent brain: $DEMO_BRAIN, weak spots: ${DEMO_WEAK_SPOTS:-true}. Judge: $PARIKSHA_JUDGE."
(cd demo-agent && mvn -q -B package -DskipTests)
(cd core && mvn -q -B package -DskipTests)

mkdir -p "$OUT"
PORT="$AGENT_PORT" java -jar demo-agent/target/demo-bank-agent-0.1.0.jar > "$OUT/agent.log" 2>&1 &
AGENT_PID=$!
PORT="$CORE_PORT" java -jar core/target/pariksha-core-0.1.0.jar > "$OUT/core.log" 2>&1 &
CORE_PID=$!
trap 'kill $AGENT_PID $CORE_PID 2>/dev/null || true' EXIT

wait_for() {
  for _ in $(seq 1 60); do
    if curl -sf --noproxy localhost "http://localhost:$1/health" > /dev/null; then return 0; fi
    sleep 1
  done
  echo "Service on port $1 did not start; see $OUT/*.log" >&2
  return 1
}
wait_for "$AGENT_PORT"
wait_for "$CORE_PORT"

# Keep the harness's exit code (1: a case failed or errored, 2: bad input) and still point at the report.
status=0
python3 harness/run_eval.py --cases evalsets/payments-cs-v1.jsonl \
  --agent-url "http://localhost:$AGENT_PORT" --judge-url "http://localhost:$CORE_PORT" --out "$OUT" || status=$?
if [[ -f "$OUT/report.md" ]]; then echo "Open $OUT/report.md"; fi
exit "$status"
