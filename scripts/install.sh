#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

SANDGATE_DIR="${SANDGATE_DIR:-$HOME/sandgate}"
BIN_DIR="$HOME/.local/bin"
BIN_PATH="$BIN_DIR/sandgate.py"
RUN_SELFCHECK=1

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --dir <path>      Base working directory (default: \$HOME/sandgate)
  --no-selfcheck    Skip end-to-end self-check after starting service
  -h, --help        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir)
      SANDGATE_DIR="$2"
      shift 2
      ;;
    --no-selfcheck)
      RUN_SELFCHECK=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

OS="$(uname -s)"

# Pick a stable Python 3 binary
if [[ "$OS" == "Darwin" && -x "/usr/bin/python3" ]]; then
  PYTHON_BIN="/usr/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: python3 not found in PATH." >&2
  exit 1
fi

echo "==> Installing sandgate"
echo "    OS:           $OS"
echo "    Python:       $PYTHON_BIN"
echo "    Binary:       $BIN_PATH"
echo "    Working dir:  $SANDGATE_DIR"

mkdir -p "$SANDGATE_DIR/queue" "$SANDGATE_DIR/results" "$SANDGATE_DIR/audit" "$BIN_DIR"
cp "$REPO_ROOT/sandgate.py" "$BIN_PATH"
chmod +x "$BIN_PATH"
"$PYTHON_BIN" -m py_compile "$BIN_PATH"

render_template() {
  local tmpl="$1"
  local out="$2"
  "$PYTHON_BIN" - "$tmpl" "$out" "$HOME" "$PYTHON_BIN" "$BIN_PATH" "$SANDGATE_DIR" <<'PY'
import sys
from pathlib import Path

tmpl_path, out_path, home_dir, python_bin, bin_path, sandgate_dir = sys.argv[1:7]
content = Path(tmpl_path).read_text(encoding="utf-8")
content = (
    content.replace("{{HOME}}", home_dir)
    .replace("{{PYTHON_BIN}}", python_bin)
    .replace("{{BIN_PATH}}", bin_path)
    .replace("{{SANDGATE_DIR}}", sandgate_dir)
)
Path(out_path).parent.mkdir(parents=True, exist_ok=True)
Path(out_path).write_text(content, encoding="utf-8")
PY
}

if [[ "$OS" == "Darwin" ]]; then
  PLIST_PATH="$HOME/Library/LaunchAgents/com.local.sandgate.plist"
  UID_NUM="$(id -u)"

  render_template "$REPO_ROOT/launchd/com.local.sandgate.plist.tmpl" "$PLIST_PATH"
  plutil -lint "$PLIST_PATH" >/dev/null

  launchctl bootout "gui/$UID_NUM/com.local.sandgate" 2>/dev/null || \
    launchctl unload "$PLIST_PATH" 2>/dev/null || true

  # Wait for launchd to finish tearing down any previous instance
  for _ in $(seq 1 30); do
    if ! launchctl print "gui/$UID_NUM/com.local.sandgate" >/dev/null 2>&1; then
      break
    fi
    sleep 0.1
  done

  if ! launchctl bootstrap "gui/$UID_NUM" "$PLIST_PATH" 2>/dev/null; then
    launchctl load -w "$PLIST_PATH"
  fi

  sleep 0.5
  if ! launchctl list com.local.sandgate >/dev/null 2>&1; then
    echo "Error: com.local.sandgate failed to register in launchd." >&2
    [[ -f /tmp/sandgate.err ]] && cat /tmp/sandgate.err >&2
    exit 1
  fi
  echo "==> launchd service loaded: com.local.sandgate"
elif [[ "$OS" == "Linux" ]]; then
  UNIT_PATH="$HOME/.config/systemd/user/sandgate.service"
  render_template "$REPO_ROOT/systemd/sandgate.service.tmpl" "$UNIT_PATH"
  systemctl --user daemon-reload
  systemctl --user enable --now sandgate.service
  sleep 0.5
  systemctl --user is-active --quiet sandgate.service
  echo "==> systemd user service active: sandgate.service"
else
  echo "Error: Unsupported OS '$OS'. You can still run '$PYTHON_BIN $BIN_PATH' manually." >&2
  exit 1
fi

if [[ "$RUN_SELFCHECK" -eq 1 ]]; then
  SANDGATE_DIR="$SANDGATE_DIR" "$SCRIPT_DIR/selfcheck.sh"
fi

echo ""
echo "sandgate is ready!"
echo "  Queue dir:   $SANDGATE_DIR/queue"
echo "  Results dir: $SANDGATE_DIR/results"
echo "  Audit dir:   $SANDGATE_DIR/audit"
echo "  Prompt:      $REPO_ROOT/prompts/agent-prompt.md"
