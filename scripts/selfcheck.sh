#!/usr/bin/env bash
set -euo pipefail

SANDGATE_DIR="${SANDGATE_DIR:-$HOME/sandgate}"

if [[ "$(uname -s)" == "Darwin" && -x "/usr/bin/python3" ]]; then
  PYTHON_BIN="/usr/bin/python3"
else
  PYTHON_BIN="$(command -v python3)"
fi

"$PYTHON_BIN" - "$SANDGATE_DIR" <<'PY'
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

base = Path(sys.argv[1])
req_id = f"selfcheck-{os.getpid()}"
q_tmp = base / "queue" / f"{req_id}.json.tmp"
q_final = base / "queue" / f"{req_id}.json"
res_file = base / "results" / f"{req_id}.json"

payload = {"cmd": "echo sandgate-ok && uname -s && which sh", "timeout": 15}
q_tmp.write_text(json.dumps(payload), encoding="utf-8")
os.replace(q_tmp, q_final)

deadline = time.time() + 15
while time.time() < deadline:
    if res_file.exists():
        break
    time.sleep(0.1)

if not res_file.exists():
    print(f"ERROR: Timed out waiting for {res_file}", file=sys.stderr)
    sys.exit(1)

result = json.loads(res_file.read_text(encoding="utf-8"))
print("==> Self-check result:")
print(json.dumps(result, ensure_ascii=False, indent=2))

if result.get("status") != "ok" or "sandgate-ok" not in result.get("stdout", ""):
    print("ERROR: Self-check command did not succeed.", file=sys.stderr)
    sys.exit(1)

if q_final.exists():
    print(f"ERROR: Queue file {q_final} was not deleted after execution.", file=sys.stderr)
    sys.exit(1)

audit_file = base / "audit" / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
if not audit_file.exists():
    print(f"ERROR: Audit file {audit_file} not found.", file=sys.stderr)
    sys.exit(1)

found = False
for line in audit_file.read_text(encoding="utf-8").splitlines():
    try:
        rec = json.loads(line)
        if rec.get("id") == req_id:
            found = True
            break
    except json.JSONDecodeError:
        continue

if not found:
    print(f"ERROR: Audit record for {req_id} not found in {audit_file}.", file=sys.stderr)
    sys.exit(1)

print(f"==> Self-check PASSED (verified result + audit log at {audit_file})")
PY
