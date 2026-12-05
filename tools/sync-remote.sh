#!/usr/bin/env bash
# Copy the receiving-side files to the receiver over SSH (strict host keys).
#
#   tools/sync-remote.sh [--config PATH]                 dry run: show which files differ
#   tools/sync-remote.sh [--config PATH] --apply         copy changed files; the previous
#                                                        copy is kept as <file>.bak-<timestamp>
#   ... --restart                                        also restart a running receiver
#                                                        (the sender reconnects in ~1-2 s)
#   ... --only receiver|extras                           sync only that group
#   ... --extra SRC=DST[:MODE]                           add a file: SRC relative to the repo,
#                                                        DST relative to the remote $HOME (or
#                                                        absolute); MODE default 755. Repeatable.
#
# The receiver group is bridge/{__init__.py,wire.py,receiver.py,remote.sh}, installed
# into <remote_dir>/bridge/ from the config. Extras are machine-specific files (for
# example a switch script) that you name yourself.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/tools/lib.sh"

CONFIG=""; APPLY=0; RESTART=0; ONLY=""
EXTRAS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --config) CONFIG="${2:-}"; shift ;;
    --apply) APPLY=1 ;;
    --restart) RESTART=1 ;;
    --only) ONLY="${2:-}"; shift
            case "$ONLY" in receiver|extras) ;; *) echo "--only receiver|extras" >&2; exit 64 ;; esac ;;
    --extra) EXTRAS+=("${2:-}"); shift ;;
    -h|--help) sed -n 2,17p "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 64 ;;
  esac
  shift
done

sab_load_ssh "$CONFIG" || exit 78
REMOTE_DIR="$(sab_get "$CONFIG" remote_dir)"
SAFE='^[A-Za-z0-9._/~-]+$'

MAP=""   # lines: src dst mode
if [ "$ONLY" != extras ]; then
  for f in __init__.py:644 wire.py:644 receiver.py:644 remote.sh:755; do
    MAP+="bridge/${f%%:*} ${REMOTE_DIR%/}/bridge/${f%%:*} ${f##*:}"$'\n'
  done
fi
if [ "$ONLY" != receiver ] && [ ${#EXTRAS[@]} -gt 0 ]; then
  for e in "${EXTRAS[@]}"; do
    src="${e%%=*}"; rest="${e#*=}"
    [ "$src" != "$e" ] || { echo "--extra needs SRC=DST[:MODE]: $e" >&2; exit 64; }
    case "$rest" in *:*) dst="${rest%:*}"; mode="${rest##*:}" ;; *) dst="$rest"; mode=755 ;; esac
    [[ "$mode" =~ ^[0-7]{3,4}$ ]] || { echo "bad mode in --extra: $e" >&2; exit 64; }
    MAP+="$src $dst $mode"$'\n'
  done
fi
[ -n "$MAP" ] || { echo "nothing to sync" >&2; exit 64; }

stamp=$(date +%Y%m%d-%H%M%S)
changed=0; pushed=()
while read -r -u 3 src dst mode; do
  [ -z "$src" ] && continue
  [ -f "$ROOT/$src" ] || { echo "MISSING in repo: $src" >&2; exit 1; }
  [[ "$dst" =~ $SAFE ]] || { echo "unsafe destination path: $dst" >&2; exit 64; }
  r="$(sab_remote_path "$dst")"
  lsum=$(shasum -a 256 "$ROOT/$src" 2>/dev/null | cut -d' ' -f1 || sha256sum "$ROOT/$src" | cut -d' ' -f1)
  rsum=$("${SSH[@]}" "sha256sum $r 2>/dev/null | cut -d' ' -f1" || true)
  if [ "$lsum" = "$rsum" ]; then
    printf '  same     %s\n' "$src"
    continue
  fi
  changed=$((changed+1))
  printf '  %-8s %s -> %s\n' "$([ -z "$rsum" ] && echo NEW || echo CHANGED)" "$src" "$dst"
  if [ $APPLY = 1 ]; then
    "${SSH[@]}" "set -e; mkdir -p \"\$(dirname $r)\"; if [ -f $r ]; then cp -p $r $r.bak-$stamp; echo \"    backup: $dst.bak-$stamp\"; fi; cat > $r.tmp.\$\$ && chmod $mode $r.tmp.\$\$ && mv -f $r.tmp.\$\$ $r" < "$ROOT/$src"
    pushed+=("$r")
  fi
done 3<<< "$MAP"

if [ $changed = 0 ]; then
  echo "receiver is in sync with the repo."
elif [ $APPLY = 0 ]; then
  echo "$changed file(s) differ. Re-run with --apply to copy them (backups: *.bak-<timestamp>)."
else
  echo "copied $changed file(s); previous versions saved as *.bak-$stamp."
  checks=""
  for r in "${pushed[@]}"; do
    case "$r" in
      *.py) checks+="python3 -m py_compile $r && " ;;
      *.sh) checks+="sh -n $r && " ;;
      *) checks+="{ head -1 $r | grep -q python && python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' $r || true; } && " ;;
    esac
  done
  "${SSH[@]}" "PYTHONDONTWRITEBYTECODE=1; export PYTHONDONTWRITEBYTECODE; ${checks}echo 'remote syntax check OK'"
fi

if [ $RESTART = 1 ]; then
  "${SSH[@]}" 'pkill -f "^python3 receiver.py --transport stdin" && echo "receiver restarted (the sender will reconnect)" || echo "no receiver running"'
fi
