#!/usr/bin/env bash
set -euo pipefail

SANDGATE_DIR="${SANDGATE_DIR:-$HOME/sandgate}"
BIN_PATH="$HOME/.local/bin/sandgate.py"
PURGE=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --dir <path>   Base working directory (default: \$HOME/sandgate)
  --purge        Also delete \$SANDGATE_DIR (including audit logs!)
  -h, --help     Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir)
      SANDGATE_DIR="$2"
      shift 2
      ;;
    --purge)
      PURGE=1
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

if [[ "$OS" == "Darwin" ]]; then
  PLIST_PATH="$HOME/Library/LaunchAgents/com.local.sandgate.plist"
  UID_NUM="$(id -u)"
  launchctl bootout "gui/$UID_NUM/com.local.sandgate" 2>/dev/null || \
    launchctl unload "$PLIST_PATH" 2>/dev/null || true
  rm -f "$PLIST_PATH"
  echo "==> Removed launchd service: com.local.sandgate"
elif [[ "$OS" == "Linux" ]]; then
  UNIT_PATH="$HOME/.config/systemd/user/sandgate.service"
  systemctl --user disable --now sandgate.service 2>/dev/null || true
  rm -f "$UNIT_PATH"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "==> Removed systemd user service: sandgate.service"
fi

rm -f "$BIN_PATH"
echo "==> Removed $BIN_PATH"

if [[ "$PURGE" -eq 1 ]]; then
  rm -rf "$SANDGATE_DIR"
  echo "==> Purged $SANDGATE_DIR"
else
  echo "==> Kept data/audit directory: $SANDGATE_DIR (pass --purge to remove)"
fi
