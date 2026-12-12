# sandgate

A lightweight, zero-dependency, file-queue-based local command execution and audit daemon for bridging sandboxed AI agents (Gemini, Claude, Codex, etc.) with your host macOS or Linux machine.

Instead of giving a sandboxed AI direct unrestricted shell access, `sandgate` exposes a simple audited dropbox (`~/sandgate/{queue,results,audit}`): the agent drops a request JSON file into `queue/`, and `sandgate` validates, executes, truncates, audits, and atomically writes the result JSON into `results/`.

## Features

- **Zero dependencies**: Pure Python 3 (3.9+) standard library.
- **Fast atomic file queue**: Polls `queue/*.json` every 0.2s (ignores `.tmp` files), writes results atomically via `.tmp` + `os.replace`, and immediately cleans up processed queue files.
- **High-risk command blocking**: Rejects dangerous patterns (`rm -rf /`, `rm -fr /`, `mkfs`, `dd if=`) before execution and logs them with `status: "blocked"`.
- **Bounded output & full audit trail**:
  - Result `stdout`/`stderr` each capped at 64 KB with a `truncated` boolean flag.
  - Daily JSONL audit log (`audit/YYYY-MM-DD.jsonl`) recording `id`, timestamps, `duration_ms`, `cwd`, `cmd`, `status`, `exit_code`, byte lengths, `stdout_sha256`, and 8 KB previews.
- **Automatic anti-bloat cleanup** (on startup & every 10 minutes):
  - Deletes `results/` files older than 24 hours.
  - Compresses non-today `audit/*.jsonl` files to `.jsonl.gz`.
  - Deletes `audit/` logs older than 30 days.
  - Caps total `audit/` directory size at 100 MB (evicting oldest files first while preserving today's log).
- **One-command deployment**: Built-in `launchd` (macOS) and `systemd --user` (Linux) installers plus end-to-end self-check.

## Quick Install

### macOS / Linux (one-liner)

```bash
git clone https://github.com/xcarson/sandgate.git ~/.local/share/sandgate && ~/.local/share/sandgate/scripts/install.sh
```

What `install.sh` does:
1. Creates `~/sandgate/{queue,results,audit}` and `~/.local/bin/sandgate.py`.
2. Renders and loads `~/Library/LaunchAgents/com.local.sandgate.plist` (macOS) or `~/.config/systemd/user/sandgate.service` (Linux).
3. Runs `scripts/selfcheck.sh` to verify end-to-end execution and audit logging.

To upgrade later:

```bash
git -C ~/.local/share/sandgate pull && ~/.local/share/sandgate/scripts/install.sh
```

Custom working directory:

```bash
./scripts/install.sh --dir /path/to/sandgate
```

## Protocol

### 1. Submit a request

Atomically write a JSON file to `~/sandgate/queue/<id>.json` (write `<id>.json.tmp`, then rename to `<id>.json`):

```json
{
  "cmd": "echo hello && which ssh kubectl",
  "cwd": "/Users/alice",
  "timeout": 120
}
```

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `cmd` | Yes | — | Executed via login shell (`/bin/zsh -lc` on macOS, `/bin/bash -lc` or `/bin/sh -c` on Linux) |
| `cwd` | No | `$HOME` | Working directory (`~` is expanded) |
| `timeout` | No | `120` | Seconds; capped at `600` |

### 2. Read the result

Poll for `~/sandgate/results/<id>.json`:

```json
{
  "id": "selfcheck-12345",
  "status": "ok",
  "exit_code": 0,
  "stdout": "hello\n/usr/bin/ssh\n/opt/homebrew/bin/kubectl\n",
  "stderr": "",
  "truncated": false,
  "stdout_bytes": 45,
  "stderr_bytes": 0,
  "duration_ms": 58,
  "ts_start": "2026-12-12T16:10:00.100+08:00",
  "ts_end": "2026-12-12T16:10:00.158+08:00",
  "cwd": "/Users/alice",
  "cmd": "echo hello && which ssh kubectl"
}
```

`status` values: `ok` | `error` | `timeout` | `blocked`.

### 3. Prompting your AI Agent

Authorize your AI session to read/write `~/sandgate`, then paste the instructions from [`prompts/agent-prompt.md`](prompts/agent-prompt.md).

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `SANDGATE_DIR` | `$HOME/sandgate` | Base directory containing `queue/`, `results/`, `audit/` |
| `SANDGATE_SHELL` | `/bin/zsh` (fallback `/bin/bash`, `/bin/sh`) | Shell used to execute commands |
| `SANDGATE_POLL_INTERVAL` | `0.2` | Queue polling interval in seconds |
| `SANDGATE_DEFAULT_TIMEOUT` | `120` | Default command timeout in seconds |
| `SANDGATE_MAX_TIMEOUT` | `600` | Maximum allowed timeout in seconds |
| `SANDGATE_RESULT_MAX_BYTES` | `65536` | Per-stream truncation limit in result JSON |
| `SANDGATE_PREVIEW_MAX_BYTES` | `8192` | Per-stream preview limit in audit JSONL |
| `SANDGATE_RESULTS_RETENTION_HOURS` | `24` | Retention window for `results/` |
| `SANDGATE_AUDIT_RETENTION_DAYS` | `30` | Retention window for `audit/` |
| `SANDGATE_AUDIT_MAX_MB` | `100` | Max total size of `audit/` directory |

## Testing & Uninstall

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

Run end-to-end self-check:

```bash
./scripts/selfcheck.sh
```

Uninstall (keeps `~/sandgate` audit logs by default; pass `--purge` to delete everything):

```bash
./scripts/uninstall.sh
```

## License

MIT
