#!/usr/bin/env bash
# Build the demo agent and Pariksha core, start both, run the eval set, then stop them.
#
#   ./run_demo.sh                                  # no model key: scripted agent, judge off (stub)
#   ANTHROPIC_API_KEY=... ./run_demo.sh            # LLM agent (Embabel) and LLM judge (Spring AI)
#   DEMO_WEAK_SPOTS=false ./run_demo.sh            # agent without its deliberate flaws
#
# Exit codes:
#   0, 1, 2, 4  the harness's own codes, passed through (see harness/README.md); with the stub
#               judge a run without failures exits 4, because its cases have no verdict
#   3        the demo could not be set up: a missing tool, a bad setting, a port in use, a build
#            that failed, or a service that did not start
#   129/130/143  stopped by a closed terminal, Ctrl-C or SIGTERM; both services are stopped first
#
# The key is read from your shell only. Never put it in a file in this repo.
set -uo pipefail
cd "$(dirname "$0")"

setup_error() {
  echo "error: $*" >&2
  exit 3
}

for tool in java mvn python3 curl; do
  command -v "$tool" > /dev/null || setup_error "$tool is not installed or not on PATH"
done

if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
  export DEMO_BRAIN="${DEMO_BRAIN:-llm}" PARIKSHA_JUDGE="${PARIKSHA_JUDGE:-llm}"
else
  export DEMO_BRAIN="${DEMO_BRAIN:-scripted}" PARIKSHA_JUDGE="${PARIKSHA_JUDGE:-stub}"
fi
export DEMO_WEAK_SPOTS="${DEMO_WEAK_SPOTS:-true}"
case "$DEMO_BRAIN" in scripted|llm) ;; *) setup_error "DEMO_BRAIN must be scripted or llm, not '$DEMO_BRAIN'";; esac
case "$PARIKSHA_JUDGE" in stub|llm) ;; *) setup_error "PARIKSHA_JUDGE must be stub or llm, not '$PARIKSHA_JUDGE'";; esac
case "$DEMO_WEAK_SPOTS" in true|false) ;; *) setup_error "DEMO_WEAK_SPOTS must be true or false, not '$DEMO_WEAK_SPOTS'";; esac
if [[ ( "$DEMO_BRAIN" == llm || "$PARIKSHA_JUDGE" == llm ) && -z "${ANTHROPIC_API_KEY:-}" ]]; then
  setup_error "DEMO_BRAIN=llm or PARIKSHA_JUDGE=llm needs ANTHROPIC_API_KEY in your shell"
fi

AGENT_PORT="${AGENT_PORT:-8081}"
CORE_PORT="${CORE_PORT:-8090}"
for port in "$AGENT_PORT" "$CORE_PORT"; do
  [[ "$port" =~ ^[0-9]+$ ]] && (( port > 0 && port < 65536 )) || setup_error "port '$port' is not a valid port number"
  # Something already listening would answer in place of our service and give a wrong report.
  if (exec 3<> "/dev/tcp/127.0.0.1/$port") 2> /dev/null; then
    setup_error "port $port is already in use; stop that program or set AGENT_PORT/CORE_PORT"
  fi
done
[[ "$AGENT_PORT" != "$CORE_PORT" ]] || setup_error "AGENT_PORT and CORE_PORT must differ"

OUT="${OUT:-runs/$(date +%Y%m%d-%H%M%S)-${DEMO_BRAIN}}"
# Never write through a symlink: the folder must be a real folder you own, and the logs get fresh
# random names created by mktemp (O_EXCL), so nothing planted in the folder is ever opened.
[[ -L "$OUT" ]] && setup_error "output folder $OUT is a symlink; give the real folder"
mkdir -p "$OUT" 2> /dev/null && [[ -d "$OUT" && ! -L "$OUT" && -O "$OUT" && -w "$OUT" ]] \
  || setup_error "can't use output folder $OUT: it must be a writable folder you own"
AGENT_LOG=$(mktemp "$OUT/agent-XXXXXX.log") && CORE_LOG=$(mktemp "$OUT/core-XXXXXX.log") \
  || setup_error "can't create log files in $OUT"

# Cleanup runs on every way out: normal exit, setup error, Ctrl-C (INT), kill (TERM) and a closed
# terminal (HUP). It stops the harness and both services, waits up to 15 seconds for them to go,
# then forces them, so no Java process is left holding a port.
AGENT_PID="" CORE_PID="" HARNESS_PID="" STOPPED=0
stop_services() {
  [[ "$STOPPED" == 1 ]] && return 0
  STOPPED=1
  local pids=() pid alive
  for pid in "$HARNESS_PID" "$AGENT_PID" "$CORE_PID"; do [[ -n "$pid" ]] && pids+=("$pid"); done
  (( ${#pids[@]} )) || return 0
  kill "${pids[@]}" 2> /dev/null || true
  for _ in $(seq 1 30); do
    alive=0
    for pid in "${pids[@]}"; do kill -0 "$pid" 2> /dev/null && alive=1; done
    (( alive )) || break
    sleep 0.5
  done
  kill -9 "${pids[@]}" 2> /dev/null || true
  wait "${pids[@]}" 2> /dev/null || true
}
on_signal() {
  echo "interrupted; stopping the demo services" >&2
  stop_services
  exit "$1"
}
trap stop_services EXIT
trap 'on_signal 130' INT
trap 'on_signal 143' TERM
trap 'on_signal 129' HUP

echo "Agent brain: $DEMO_BRAIN, weak spots: $DEMO_WEAK_SPOTS. Judge: $PARIKSHA_JUDGE."
(cd demo-agent && mvn -q -B package -DskipTests) || setup_error "demo agent build failed"
(cd core && mvn -q -B package -DskipTests) || setup_error "core build failed"

PORT="$AGENT_PORT" java -jar demo-agent/target/demo-bank-agent-0.1.0.jar > "$AGENT_LOG" 2>&1 &
AGENT_PID=$!
PORT="$CORE_PORT" java -jar core/target/pariksha-core-0.1.0.jar > "$CORE_LOG" 2>&1 &
CORE_PID=$!

# Wait for our own process to answer; stop early if it died.
wait_for() {
  local name=$1 port=$2 pid=$3 log=$4
  for _ in $(seq 1 90); do
    kill -0 "$pid" 2> /dev/null || setup_error "$name stopped while starting; see $log"
    if curl -sf --noproxy localhost "http://localhost:$port/health" > /dev/null; then return 0; fi
    sleep 1
  done
  setup_error "$name did not answer on port $port within 90 seconds; see $log"
}
wait_for "demo agent" "$AGENT_PORT" "$AGENT_PID" "$AGENT_LOG"
wait_for "core" "$CORE_PORT" "$CORE_PID" "$CORE_LOG"

# The harness runs in the background so a signal reaches the trap at once instead of waiting for
# the whole run. Its exit code (1: a case failed or errored, 2: bad input, 4: incomplete) is passed through.
python3 harness/run_eval.py --cases evalsets/payments-cs-v1.jsonl \
  --agent-url "http://localhost:$AGENT_PORT" --judge-url "http://localhost:$CORE_PORT" --out "$OUT" &
HARNESS_PID=$!
status=0
wait "$HARNESS_PID" || status=$?
HARNESS_PID=""
if [[ -f "$OUT/report.md" ]]; then echo "Open $OUT/report.md"; fi
exit "$status"
