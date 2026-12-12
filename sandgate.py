#!/usr/bin/env python3
"""sandgate: File-queue-based local command execution and audit daemon.

Bridges sandboxed AI agents and the host machine through an audited,
rate-cleanable filesystem dropbox with high-risk command blocking.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__version__ = "0.1.0"


def _default_shell() -> str:
    env_shell = os.environ.get("SANDGATE_SHELL")
    if env_shell:
        return env_shell
    for candidate in ("/bin/zsh", "/bin/bash", "/bin/sh"):
        if os.path.exists(candidate):
            return candidate
    return "/bin/sh"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


HOME_DIR = Path.home()
BASE_DIR = Path(os.path.expanduser(os.environ.get("SANDGATE_DIR", str(HOME_DIR / "sandgate"))))
QUEUE_DIR = BASE_DIR / "queue"
RESULTS_DIR = BASE_DIR / "results"
AUDIT_DIR = BASE_DIR / "audit"
SHELL_BIN = _default_shell()

POLL_INTERVAL_SECONDS = _env_float("SANDGATE_POLL_INTERVAL", 0.2)
CLEANUP_INTERVAL_SECONDS = 600.0  # 10 minutes
DEFAULT_TIMEOUT_SECONDS = _env_float("SANDGATE_DEFAULT_TIMEOUT", 120.0)
MAX_TIMEOUT_SECONDS = _env_float("SANDGATE_MAX_TIMEOUT", 600.0)

RESULT_MAX_BYTES = _env_int("SANDGATE_RESULT_MAX_BYTES", 64 * 1024)  # 64 KB
PREVIEW_MAX_BYTES = _env_int("SANDGATE_PREVIEW_MAX_BYTES", 8 * 1024)  # 8 KB

RESULTS_RETENTION_SECONDS = _env_int("SANDGATE_RESULTS_RETENTION_HOURS", 24) * 3600
AUDIT_RETENTION_SECONDS = _env_int("SANDGATE_AUDIT_RETENTION_DAYS", 30) * 24 * 3600
AUDIT_MAX_TOTAL_BYTES = _env_int("SANDGATE_AUDIT_MAX_MB", 100) * 1024 * 1024

BLOCKED_PATTERNS = [
    re.compile(r"(^|\s)rm\s+-[a-zA-Z]*r[a-zA-Z]*f\s+/\s*$", re.MULTILINE),
    re.compile(r"(^|\s)rm\s+-[a-zA-Z]*f[a-zA-Z]*r\s+/\s*$", re.MULTILINE),
    re.compile(r"(^|\s)mkfs\b", re.MULTILINE),
    re.compile(r"(^|\s)dd\s+if=", re.MULTILINE),
]

_running = True


def _handle_signal(signum: int, _frame: Any) -> None:
    global _running
    _running = False
    _log_err(f"Received signal {signum}, shutting down gracefully.")


def _log_err(msg: str) -> None:
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    sys.stderr.write(f"[{ts}] sandgate: {msg}\n")
    sys.stderr.flush()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _today_audit_filename() -> str:
    return f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"


def ensure_directories() -> None:
    for directory in (QUEUE_DIR, RESULTS_DIR, AUDIT_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def check_blocked(cmd: str) -> Optional[str]:
    for pattern in BLOCKED_PATTERNS:
        if pattern.search(cmd):
            return pattern.pattern
    return None


def atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def append_audit_record(record: Dict[str, Any]) -> None:
    audit_file = AUDIT_DIR / _today_audit_filename()
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(audit_file, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def parse_timeout(raw_timeout: Any) -> float:
    if raw_timeout is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        val = float(raw_timeout)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if val <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return min(val, MAX_TIMEOUT_SECONDS)


def run_command(cmd: str, cwd: str, timeout: float) -> Tuple[str, Optional[int], bytes, bytes]:
    shell_flag = "-lc" if os.path.basename(SHELL_BIN) in ("zsh", "bash") else "-c"
    proc = subprocess.Popen(
        [SHELL_BIN, shell_flag, cmd],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out_bytes, err_bytes = proc.communicate(timeout=timeout)
        exit_code = proc.returncode
        status = "ok" if exit_code == 0 else "error"
        return status, exit_code, out_bytes or b"", err_bytes or b""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            _log_err(f"Failed to killpg {proc.pid}: {exc}")
        try:
            out_bytes, err_bytes = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out_bytes, err_bytes = proc.communicate()
        return "timeout", None, out_bytes or b"", err_bytes or b""


def process_request_file(queue_file: Path) -> None:
    req_id = queue_file.stem
    ts_start = _now_iso()
    t0 = time.monotonic()

    cmd = ""
    cwd = str(HOME_DIR)
    status = "error"
    exit_code: Optional[int] = None
    out_bytes = b""
    err_bytes = b""
    error_detail: Optional[str] = None

    try:
        try:
            raw_text = queue_file.read_text(encoding="utf-8")
            req = json.loads(raw_text)
        except Exception as exc:
            error_detail = f"Invalid request JSON: {exc}"
            err_bytes = error_detail.encode("utf-8")
            req = None

        if isinstance(req, dict):
            raw_cmd = req.get("cmd")
            if not isinstance(raw_cmd, str) or not raw_cmd.strip():
                error_detail = "Missing or invalid 'cmd' field"
                err_bytes = error_detail.encode("utf-8")
            else:
                cmd = raw_cmd
                raw_cwd = req.get("cwd")
                if isinstance(raw_cwd, str) and raw_cwd.strip():
                    cwd = os.path.expanduser(raw_cwd.strip())
                else:
                    cwd = str(HOME_DIR)
                timeout = parse_timeout(req.get("timeout"))

                matched_pattern = check_blocked(cmd)
                if matched_pattern is not None:
                    status = "blocked"
                    exit_code = None
                    error_detail = f"Command blocked by high-risk rule: {matched_pattern}"
                    err_bytes = error_detail.encode("utf-8")
                elif not os.path.isdir(cwd):
                    status = "error"
                    exit_code = None
                    error_detail = f"Working directory does not exist: {cwd}"
                    err_bytes = error_detail.encode("utf-8")
                else:
                    try:
                        status, exit_code, out_bytes, err_bytes = run_command(cmd, cwd, timeout)
                        if status == "timeout":
                            error_detail = f"Command timed out after {timeout:g}s"
                    except Exception as exc:
                        status = "error"
                        exit_code = None
                        error_detail = f"Execution error: {exc}"
                        err_bytes = error_detail.encode("utf-8")
        elif req is not None:
            error_detail = "Request JSON root must be an object"
            err_bytes = error_detail.encode("utf-8")

        ts_end = _now_iso()
        duration_ms = int(round((time.monotonic() - t0) * 1000))

        stdout_bytes_len = len(out_bytes)
        stderr_bytes_len = len(err_bytes)
        stdout_sha256 = hashlib.sha256(out_bytes).hexdigest()

        stdout_truncated = stdout_bytes_len > RESULT_MAX_BYTES
        stderr_truncated = stderr_bytes_len > RESULT_MAX_BYTES
        truncated = stdout_truncated or stderr_truncated

        result_stdout = out_bytes[:RESULT_MAX_BYTES].decode("utf-8", errors="replace")
        result_stderr = err_bytes[:RESULT_MAX_BYTES].decode("utf-8", errors="replace")

        stdout_preview = out_bytes[:PREVIEW_MAX_BYTES].decode("utf-8", errors="replace")
        stderr_preview = err_bytes[:PREVIEW_MAX_BYTES].decode("utf-8", errors="replace")

        result_payload: Dict[str, Any] = {
            "id": req_id,
            "status": status,
            "exit_code": exit_code,
            "stdout": result_stdout,
            "stderr": result_stderr,
            "truncated": truncated,
            "stdout_bytes": stdout_bytes_len,
            "stderr_bytes": stderr_bytes_len,
            "duration_ms": duration_ms,
            "ts_start": ts_start,
            "ts_end": ts_end,
            "cwd": cwd,
            "cmd": cmd,
        }
        if error_detail is not None:
            result_payload["error"] = error_detail

        audit_record: Dict[str, Any] = {
            "id": req_id,
            "ts_start": ts_start,
            "ts_end": ts_end,
            "duration_ms": duration_ms,
            "cwd": cwd,
            "cmd": cmd,
            "status": status,
            "exit_code": exit_code,
            "stdout_bytes": stdout_bytes_len,
            "stderr_bytes": stderr_bytes_len,
            "stdout_sha256": stdout_sha256,
            "stdout_preview": stdout_preview,
            "stderr_preview": stderr_preview,
        }

        atomic_write_json(RESULTS_DIR / f"{req_id}.json", result_payload)
        append_audit_record(audit_record)
    finally:
        try:
            queue_file.unlink(missing_ok=True)
        except OSError as exc:
            _log_err(f"Failed to remove processed queue file {queue_file}: {exc}")


def run_cleanup() -> None:
    now = time.time()
    today_name = _today_audit_filename()

    # 1. Delete files in results/ older than retention window (default 24h).
    try:
        for entry in RESULTS_DIR.iterdir():
            if not entry.is_file():
                continue
            try:
                st = entry.stat()
                if now - st.st_mtime > RESULTS_RETENTION_SECONDS:
                    entry.unlink(missing_ok=True)
            except OSError as exc:
                _log_err(f"Cleanup results error for {entry}: {exc}")
    except OSError as exc:
        _log_err(f"Failed scanning results dir: {exc}")

    # 2. Compress non-today .jsonl files in audit/ to .jsonl.gz and remove originals.
    try:
        for entry in AUDIT_DIR.iterdir():
            if not entry.is_file():
                continue
            if entry.name == today_name or not entry.name.endswith(".jsonl"):
                continue
            gz_path = entry.with_name(entry.name + ".gz")
            tmp_gz = entry.with_name(f".{entry.name}.gz.{os.getpid()}.tmp")
            try:
                st = entry.stat()
                with open(entry, "rb") as src, gzip.open(tmp_gz, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.utime(tmp_gz, (st.st_atime, st.st_mtime))
                os.replace(tmp_gz, gz_path)
                entry.unlink(missing_ok=True)
            except OSError as exc:
                _log_err(f"Failed compressing audit file {entry}: {exc}")
                try:
                    tmp_gz.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError as exc:
        _log_err(f"Failed scanning audit dir for compression: {exc}")

    # 3. Delete audit log files older than retention window (default 30 days).
    try:
        for entry in AUDIT_DIR.iterdir():
            if not entry.is_file():
                continue
            if entry.name == today_name or entry.name.endswith(".tmp"):
                continue
            try:
                st = entry.stat()
                if now - st.st_mtime > AUDIT_RETENTION_SECONDS:
                    entry.unlink(missing_ok=True)
            except OSError as exc:
                _log_err(f"Cleanup old audit file error for {entry}: {exc}")
    except OSError as exc:
        _log_err(f"Failed scanning audit dir for age cleanup: {exc}")

    # 4. Enforce total size cap on audit/ (default 100 MB), evicting oldest by mtime.
    try:
        total_size = 0
        evictable = []
        for entry in AUDIT_DIR.iterdir():
            if not entry.is_file():
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            total_size += st.st_size
            if entry.name != today_name and not entry.name.endswith(".tmp"):
                evictable.append((st.st_mtime, st.st_size, entry))

        if total_size > AUDIT_MAX_TOTAL_BYTES:
            evictable.sort(key=lambda item: item[0])
            for _mtime, size, entry in evictable:
                if total_size <= AUDIT_MAX_TOTAL_BYTES:
                    break
                try:
                    entry.unlink(missing_ok=True)
                    total_size -= size
                except OSError as exc:
                    _log_err(f"Failed evicting audit file {entry}: {exc}")
    except OSError as exc:
        _log_err(f"Failed enforcing audit dir size limit: {exc}")


def list_queue_files() -> List[Path]:
    files: List[Tuple[float, str, Path]] = []
    try:
        for entry in QUEUE_DIR.iterdir():
            name = entry.name
            if not name.endswith(".json") or name.endswith(".tmp") or name.startswith("."):
                continue
            if not entry.is_file():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            files.append((mtime, name, entry))
    except OSError as exc:
        _log_err(f"Failed scanning queue dir: {exc}")
        return []
    files.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in files]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="sandgate file-queue command execution daemon")
    parser.add_argument("--version", action="version", version=f"sandgate {__version__}")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run cleanup and process currently queued requests once, then exit.",
    )
    args = parser.parse_args(argv)

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    ensure_directories()
    run_cleanup()
    last_cleanup = time.monotonic()

    while _running:
        now_mono = time.monotonic()
        if now_mono - last_cleanup >= CLEANUP_INTERVAL_SECONDS:
            run_cleanup()
            last_cleanup = now_mono

        queue_files = list_queue_files()
        for qf in queue_files:
            if not _running:
                break
            if not qf.exists():
                continue
            try:
                process_request_file(qf)
            except Exception as exc:
                _log_err(f"Unhandled error processing {qf}: {exc}")

        if args.once:
            break

        if _running:
            time.sleep(POLL_INTERVAL_SECONDS)

    return 0


if __name__ == "__main__":
    sys.exit(main())
