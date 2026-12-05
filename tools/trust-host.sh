#!/usr/bin/env bash
# Enrol a receiver's SSH host key, but only after checking it against a fingerprint
# you read on the receiver itself (not over the network you are trying to trust).
#
#   tools/trust-host.sh HOST --fingerprint SHA256:xxxx [--port N] [--type ed25519]
#                            [--known-hosts FILE]
#
# On the receiver (console, or an SSH session you already trust), get the fingerprint:
#   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
#
# Behaviour:
#   - scans HOST's key of --type (default ed25519) with ssh-keyscan;
#   - fingerprint equal to --fingerprint  -> appends the key to the known_hosts file
#                                            (default ~/.ssh/known_hosts), exit 0;
#   - fingerprint different               -> refuses, file untouched, exit 2;
#   - HOST already has a key of this type -> exit 0 if it is the same key, otherwise
#                                            refuses (never overwrites), exit 3.
set -euo pipefail

usage() { sed -n 2,18p "$0"; exit 64; }
HOST=""; FP=""; PORT=22; TYPE=ed25519; KH="$HOME/.ssh/known_hosts"
while [ $# -gt 0 ]; do
  case "$1" in
    --fingerprint) FP="${2:-}"; shift ;;
    --port) PORT="${2:-}"; shift ;;
    --type) TYPE="${2:-}"; shift ;;
    --known-hosts) KH="${2:-}"; shift ;;
    -h|--help) usage ;;
    -*) echo "unknown option: $1" >&2; exit 64 ;;
    *) [ -z "$HOST" ] || usage; HOST="$1" ;;
  esac
  shift
done
[ -n "$HOST" ] && [ -n "$FP" ] || usage
[[ "$HOST" =~ ^[A-Za-z0-9._:%][A-Za-z0-9._:%-]*$ ]] || { echo "invalid host: $HOST" >&2; exit 64; }
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "invalid port: $PORT" >&2; exit 64; }
[[ "$TYPE" =~ ^(ed25519|ecdsa|rsa)$ ]] || { echo "invalid --type: $TYPE" >&2; exit 64; }
[[ "$FP" =~ ^SHA256:[A-Za-z0-9+/]+=*$ ]] || { echo "--fingerprint must look like SHA256:..." >&2; exit 64; }

# known_hosts name: "host" on port 22, "[host]:port" otherwise (what ssh looks up)
if [ "$PORT" = 22 ]; then NAME="$HOST"; else NAME="[$HOST]:$PORT"; fi
case "$TYPE" in ed25519) KT=ssh-ed25519 ;; rsa) KT=ssh-rsa ;; ecdsa) KT=ecdsa-sha2-nistp256 ;; esac

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
ssh-keyscan -T 5 -p "$PORT" -t "$TYPE" -- "$HOST" 2>/dev/null | grep -v '^#' > "$tmp/scan" || true
[ -s "$tmp/scan" ] || { echo "no $TYPE host key received from $HOST:$PORT" >&2; exit 1; }
[ "$(wc -l < "$tmp/scan")" -eq 1 ] || { echo "unexpected ssh-keyscan output" >&2; exit 1; }
got="$(ssh-keygen -lf "$tmp/scan" | awk '{print $2}')"
key="$(awk '{print $2, $3}' "$tmp/scan")"           # "<keytype> <base64>"

# An existing entry for this name and key type wins: never overwrite it.
if [ -f "$KH" ]; then
  existing="$(ssh-keygen -F "$NAME" -f "$KH" 2>/dev/null | grep -v '^#' | awk -v t="$KT" '$2==t {print $2, $3}' || true)"
  if [ -n "$existing" ]; then
    if printf '%s\n' "$existing" | grep -qxF "$key"; then
      [ "$got" = "$FP" ] && { echo "already trusted: $NAME ($got)"; exit 0; }
    fi
    echo "REFUSED: $KH already has a different $TYPE key for $NAME." >&2
    echo "  If the receiver was really reinstalled, remove the old entry yourself" >&2
    echo "  (ssh-keygen -R '$NAME' -f '$KH') after checking why it changed." >&2
    exit 3
  fi
fi

if [ "$got" != "$FP" ]; then
  echo "REFUSED: fingerprint mismatch for $NAME" >&2
  echo "  scanned:  $got" >&2
  echo "  expected: $FP" >&2
  echo "  Do not connect. Someone may be intercepting the connection, or the" >&2
  echo "  fingerprint was read from a different key." >&2
  exit 2
fi

mkdir -p "$(dirname "$KH")"
printf '%s %s\n' "$NAME" "$key" >> "$KH"
echo "trusted: $NAME $TYPE $got -> $KH"
