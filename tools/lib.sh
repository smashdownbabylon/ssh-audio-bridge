# Shared helpers for tools/*.sh (sourced, not executed). Bash 3.2 compatible.
# Requires ROOT to be set to the repository root.

if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; else PY="$(command -v python3)"; fi

# sab_load_ssh CONFIG -> fills the SSH array (strict host keys, ends with "-- destination")
sab_load_ssh() {
  local tmp; tmp="$(mktemp)"
  if ! "$PY" "$ROOT/tools/sabcfg.py" ${1:+--config "$1"} ssh > "$tmp"; then
    rm -f "$tmp"; return 78
  fi
  SSH=()
  while IFS= read -r -d '' a; do SSH+=("$a"); done < "$tmp"
  rm -f "$tmp"
}

# sab_get CONFIG KEY -> prints the value
sab_get() { "$PY" "$ROOT/tools/sabcfg.py" ${1:+--config "$1"} get "$2"; }

# sab_remote_path PATH -> a path for the remote shell: "~/x" becomes "$HOME/x"
sab_remote_path() {
  case "$1" in
    "~/"*) printf '"$HOME"/%s' "${1#\~/}" ;;
    /*) printf '%s' "$1" ;;
    *) printf '"$HOME"/%s' "$1" ;;
  esac
}
