#!/bin/sh
# ssh-audio-bridge: receiving-side entry point. The sender runs this over SSH and
# writes the framed audio stream to its stdin.
#
# Configured by environment variables (the sender sets them from its config):
#   SAB_SINK_TARGET  PipeWire node for pw-cat (--target); unset = default output
#   SAB_SINK_CMD     full sink command reading s16le on stdin (overrides pw-cat)
#   SAB_FLAG_FILE    optional on/off switch file. Unset = always play. Set = play only
#                    while the file contains "1", otherwise drain and discard, so a
#                    reconnecting sender never takes the device from another app.
#                    A relative path is relative to the runtime directory.
#   SAB_RATE SAB_CHANNELS SAB_CHUNK_MS   stream format (default 48000 / 2 / 5)
#   SAB_TARGET_MS    receiver buffer target in ms (default 200)
#   SAB_STATS_FILE   receiver statistics file; relative = under the runtime directory
#   SAB_PRINT_CONFIG=1  print the resolved settings and exit 0 without reading stdin
#
# Runtime directory: $XDG_RUNTIME_DIR, or /run/user/<uid> when it is unset (as it can
# be for non-interactive SSH sessions without pam_systemd).
RATE="${SAB_RATE:-48000}"
CH="${SAB_CHANNELS:-2}"
CHUNK="${SAB_CHUNK_MS:-5}"
TARGET_MS="${SAB_TARGET_MS:-200}"
RUNDIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

abspath() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$RUNDIR" "$1" ;; esac; }

STATS="$(abspath "${SAB_STATS_FILE:-ssh-audio-bridge/receiver-stats.log}")"

FLAG=""
play=1
if [ -n "${SAB_FLAG_FILE:-}" ]; then
    FLAG="$(abspath "$SAB_FLAG_FILE")"
    [ "$(tr -d '[:space:]' 2>/dev/null < "$FLAG")" = 1 ] || play=0
fi

PWCAT="$(command -v pw-cat 2>/dev/null)"
if [ "$play" = 1 ]; then
    if [ -n "${SAB_SINK_CMD:-}" ]; then
        SINK="$SAB_SINK_CMD"
    else
        SINK="pw-cat -p -a --rate $RATE --channels $CH --format s16 -"
        [ -n "${SAB_SINK_TARGET:-}" ] && SINK="$SINK --target $SAB_SINK_TARGET"
    fi
    # Sink-paced: the sink's blocking reads (the DAC clock) pace the output.
    set -- --pace sink --target-ms "$TARGET_MS" --stats "$STATS"
else
    SINK="sh -c 'cat >/dev/null'"
    set -- --pace clock
fi

if [ "${SAB_PRINT_CONFIG:-}" = 1 ]; then
    printf 'runtime_dir=%s\nflag=%s\nplay=%s\nsink=%s\nstats=%s\npw_cat=%s\n' \
        "$RUNDIR" "${FLAG:-(none: always play)}" "$play" "$SINK" "$STATS" "${PWCAT:-missing}"
    exit 0
fi

if [ "$play" = 1 ] && [ -z "${SAB_SINK_CMD:-}" ] && [ -z "$PWCAT" ]; then
    echo "remote.sh: pw-cat not found (install PipeWire tools or set sink_command)" >&2
    exit 127
fi
[ "$play" = 1 ] && mkdir -p "$(dirname "$STATS")" 2>/dev/null

cd "$(dirname "$0")" || exit 1
exec python3 receiver.py --transport stdin --sink pipe --sr "$RATE" --ch "$CH" \
    --chunk-ms "$CHUNK" --cmd "$SINK" "$@"
