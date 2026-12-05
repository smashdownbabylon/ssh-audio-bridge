#!/usr/bin/env bash
# Drift / stall simulation for the sink-paced receiver (no audio hardware needed).
#
#   tools/sim/run-sim.sh [--local|--docker|--remote [--config PATH]] [seconds=45]
#
#   --local   run here (default on Linux). Needs python3. Do NOT use on macOS: macOS
#             pipes wake writers in big bursts and produce false underruns.
#   --docker  run --local inside a clean python:3.13-slim container (default on macOS)
#   --remote  run on the configured receiver over SSH (strict host keys), in a
#             throwaway directory, without touching the installed receiver
#
# feeder.py  sends a 440 Hz framed stream at exactly 48 kHz, stalling 80 ms every 2 s
# fakedac.py consumes like a DAC at 48 kHz x ratio (never "catches up" after starving)
# Cases: DAC +/-100 ppm, with and without a 0.7 s connect backlog.
# Pass = "underruns=0" on every line; the exit status is 0 only then.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MODE=""; CONFIG=""; SECS=45
while [ $# -gt 0 ]; do
  case "$1" in
    --local|--docker|--remote) MODE="${1#--}" ;;
    --config) CONFIG="${2:-}"; shift ;;
    -h|--help) sed -n 2,16p "$0"; exit 0 ;;
    [0-9]*) SECS="$1" ;;
    *) echo "unknown option: $1" >&2; exit 64 ;;
  esac
  shift
done
[ -n "$MODE" ] || { [ "$(uname -s)" = Linux ] && MODE=local || MODE=docker; }

# The simulation itself (bash; run locally, in a container or remotely).
# Arguments: <dir containing bridge/ and tools/sim/> <seconds>
SIM='set -eu
SRC="$1"; SECS="$2"; W="$(mktemp -d)"; trap "rm -rf \"$W\"" EXIT
mkdir -p "$W/bridge"; cp "$SRC/bridge/wire.py" "$SRC/bridge/receiver.py" "$W/bridge/"
touch "$W/bridge/__init__.py"; cp "$SRC/tools/sim/feeder.py" "$SRC/tools/sim/fakedac.py" "$W/"
cd "$W"; fail=0
for lag in 0.7 0; do for r in 1.0001 0.9999; do
  rm -f st.log
  python3 feeder.py "$W" "$SECS" | (sleep $lag; python3 bridge/receiver.py --transport stdin --sink pipe \
      --pace sink --target-ms 200 --stats st.log --stats-every $((SECS-1)) --cmd "python3 fakedac.py $r" >/dev/null 2>&1)
  line="$(head -1 st.log 2>/dev/null | cut -d" " -f3-)"
  echo "backlog=${lag}s dac=$r: ${line:-NO STATS}"
  case "$line" in *" underruns=0 "*) ;; *) fail=1 ;; esac
done; done
exit $fail'

case "$MODE" in
  local)
    [ "$(uname -s)" = Linux ] || echo "warning: --local on $(uname -s) can report false underruns" >&2
    PYTHONDONTWRITEBYTECODE=1 bash -c "$SIM" sim "$ROOT" "$SECS" ;;
  docker)
    docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT:/src:ro" python:3.13-slim \
      bash -c "$SIM" sim /src "$SECS" ;;
  remote)
    . "$ROOT/tools/lib.sh"
    sab_load_ssh "$CONFIG" || exit 78
    tmp="$("${SSH[@]}" 'mktemp -d')"
    trap '"${SSH[@]}" "rm -rf $tmp" </dev/null || true' EXIT
    tar -C "$ROOT" -cf - bridge/wire.py bridge/receiver.py tools/sim/feeder.py tools/sim/fakedac.py \
      | "${SSH[@]}" "tar -C $tmp -xf -"
    "${SSH[@]}" "PYTHONDONTWRITEBYTECODE=1 bash -c $(printf '%q' "$SIM") sim $tmp $SECS" </dev/null ;;
esac
