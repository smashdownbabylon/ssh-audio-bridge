#!/usr/bin/env bash
# One-shot health check of the whole chain, run on the Mac.
#
#   tools/status.sh [--config PATH] [--label LABEL] [--instance ID] [--alsa-card CARD]
#
#   --label      LaunchAgent label to report (default local.ssh-audio-bridge)
#   --instance   app instance (default: the label, as mac/install.sh sets it)
#   --alsa-card  also show /proc/asound/CARD playback state on the receiver
#
# Reports: LaunchAgent, this install's sender, input level, last sender log line;
# receiver reachability (strict host keys), switch status (if configured), the
# resolved receiver settings, receiver/pw-cat processes, receiver stats, and the
# Raspberry Pi power state when vcgencmd exists.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/tools/lib.sh"

CONFIG=""; LABEL=local.ssh-audio-bridge; INSTANCE=""; CARD=""
while [ $# -gt 0 ]; do
  case "$1" in
    --config) CONFIG="${2:-}"; shift ;;
    --label) LABEL="${2:-}"; shift ;;
    --instance) INSTANCE="${2:-}"; shift ;;
    --alsa-card) CARD="${2:-}"; shift ;;
    -h|--help) sed -n 2,13p "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 64 ;;
  esac
  shift
done
INSTANCE="${INSTANCE:-$LABEL}"
[[ "$CARD" =~ ^[A-Za-z0-9_-]*$ ]] || { echo "invalid --alsa-card" >&2; exit 64; }
sab_load_ssh "$CONFIG" || exit 78
CFGPATH="$("$PY" "$ROOT/tools/sabcfg.py" ${CONFIG:+--config "$CONFIG"} path)"
DEVICE="$(sab_get "$CONFIG" device)"
LOGDIR="$(sab_get "$CONFIG" log_dir)"; LOGDIR="${LOGDIR/#\~/$HOME}"
SWITCH="$(sab_get "$CONFIG" switch_command)"

echo "== Mac (config $CFGPATH)"
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "  LaunchAgent $LABEL: loaded ($(launchctl print "gui/$(id -u)/$LABEL" | awk '/^\tstate =/{print $3}'))"
else
  echo "  LaunchAgent $LABEL: not loaded"
fi
"$PY" "$ROOT/mac/bridge_tray.py" --config "$CFGPATH" --instance "$INSTANCE" --status 2>/dev/null \
  | "$PY" -c 'import json,sys; s=json.load(sys.stdin); print("  sender pid: %s" % (s["senders"] or "none"))' \
  || echo "  sender pid: (status failed)"
DEVICE="$DEVICE" "$PY" - <<'EOF' 2>/dev/null || echo "  input level: (could not read; needs sounddevice + numpy)"
import os, sounddevice as sd, numpy as np
dev = os.environ["DEVICE"]
with sd.InputStream(samplerate=48000, channels=2, dtype="int16", device=dev) as st:
    d, _ = st.read(24000)
rms = int((d.astype(float) ** 2).mean() ** .5)
print("  input level (%s): RMS %d %s" % (dev, rms, "(silent: is the player's output set to it?)" if rms < 50 else "(audio present)"))
EOF
tail -1 "$LOGDIR/sender.log" 2>/dev/null | sed 's/^/  sender log: /'

echo "== Receiver (${SSH[${#SSH[@]}-1]})"
if ! "${SSH[@]}" true </dev/null 2>/tmp/sab-status-err.$$; then
  echo "  UNREACHABLE over SSH: $(tail -1 /tmp/sab-status-err.$$)"; rm -f /tmp/sab-status-err.$$; exit 1
fi
rm -f /tmp/sab-status-err.$$
[ -n "$SWITCH" ] && echo "  switch: $("${SSH[@]}" "$SWITCH status" </dev/null 2>&1 | tail -1)"
# Only ask remote.sh to resolve its settings if it is a version that understands
# SAB_PRINT_CONFIG; an older remote.sh would start a receiver instead.
RSCRIPT="$(sab_remote_path "$(sab_get "$CONFIG" remote_dir)/bridge/remote.sh")"
if "${SSH[@]}" "grep -q SAB_PRINT_CONFIG $RSCRIPT" </dev/null 2>/dev/null; then
  resolved="$("${SSH[@]}" "$("$PY" "$ROOT/tools/sabcfg.py" ${CONFIG:+--config "$CONFIG"} remote-command --print)" </dev/null 2>&1)"
  echo "$resolved" | sed 's/^/  /'
else
  resolved=""
  echo "  remote.sh: missing or an older version (no SAB_PRINT_CONFIG); run tools/sync-remote.sh"
fi
stats="$(echo "$resolved" | sed -n 's/^stats=//p')"
"${SSH[@]}" "CARD='$CARD' STATS='$stats' bash -s" <<'EOF'
ps -eo pid,etime,args | grep -E "[r]eceiver.py --transport stdin|[p]w-cat -p" | sed -E 's/--cmd .*(--pace [a-z]+).*/\1/; s/^/  /' | cut -c1-110
[ -n "$CARD" ] && echo "  $CARD playback: $(head -1 /proc/asound/$CARD/pcm0p/sub0/status 2>/dev/null || echo 'card missing')"
[ -n "$STATS" ] && tail -1 "$STATS" 2>/dev/null | sed 's/^/  receiver stats: /'
if command -v vcgencmd >/dev/null 2>&1; then
  t=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
  case "$t" in
    0x0|"") echo "  power: OK ${t}";;
    *) echo "  power: throttled=$t (0x5xxxx = under-voltage since boot; check PSU/cable)";;
  esac
fi
true
EOF
