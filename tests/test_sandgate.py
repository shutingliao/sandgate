import gzip
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "sandgate.py"


def load_sandgate():
    spec = importlib.util.spec_from_file_location("sandgate", str(SCRIPT_PATH))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestSandgate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.sg = load_sandgate()
        self.sg.BASE_DIR = self.base
        self.sg.QUEUE_DIR = self.base / "queue"
        self.sg.RESULTS_DIR = self.base / "results"
        self.sg.AUDIT_DIR = self.base / "audit"
        self.sg.ensure_directories()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _enqueue(self, req_id: str, content: str) -> Path:
        qf = self.sg.QUEUE_DIR / f"{req_id}.json"
        qf.write_text(content, encoding="utf-8")
        return qf

    def test_blocklist_rules(self) -> None:
        for dangerous in (
            "rm -rf /",
            "rm -fr /",
            "sudo rm -rxf /   ",
            "echo ok\nrm -rf /",
            "mkfs.ext4 /dev/sda1",
            "sudo mkfs /dev/disk2",
            "dd if=/dev/zero of=/dev/disk0",
            "echo hi && dd if=/dev/urandom of=/tmp/x",
        ):
            self.assertIsNotNone(self.sg.check_blocked(dangerous), f"Should block: {dangerous}")

        for safe in (
            "echo hello",
            "rm -rf /tmp/foo",
            "ls -la /",
            "which ssh kubectl",
        ):
            self.assertIsNone(self.sg.check_blocked(safe), f"Should allow: {safe}")

    def test_timeout_parsing(self) -> None:
        self.assertEqual(self.sg.parse_timeout(None), 120.0)
        self.assertEqual(self.sg.parse_timeout(15), 15.0)
        self.assertEqual(self.sg.parse_timeout(9999), 600.0)
        self.assertEqual(self.sg.parse_timeout(-1), 120.0)
        self.assertEqual(self.sg.parse_timeout("bad"), 120.0)

    def test_ok_command_and_audit(self) -> None:
        qf = self._enqueue("ok-1", json.dumps({"cmd": "echo sandgate-test", "timeout": 10}))
        self.sg.process_request_file(qf)

        self.assertFalse(qf.exists())
        res = json.loads((self.sg.RESULTS_DIR / "ok-1.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["stdout"].strip(), "sandgate-test")
        self.assertFalse(res["truncated"])

        audit_file = self.sg.AUDIT_DIR / self.sg._today_audit_filename()
        rec = json.loads(audit_file.read_text(encoding="utf-8").strip())
        self.assertEqual(rec["id"], "ok-1")
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(
            rec["stdout_sha256"],
            hashlib.sha256(res["stdout"].encode("utf-8")).hexdigest(),
        )

    def test_blocked_command(self) -> None:
        qf = self._enqueue("blk-1", json.dumps({"cmd": "rm -rf /", "timeout": 10}))
        self.sg.process_request_file(qf)

        self.assertFalse(qf.exists())
        res = json.loads((self.sg.RESULTS_DIR / "blk-1.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "blocked")
        self.assertIsNone(res["exit_code"])

    def test_timeout_command(self) -> None:
        qf = self._enqueue("to-1", json.dumps({"cmd": "sleep 5", "timeout": 0.4}))
        self.sg.process_request_file(qf)

        res = json.loads((self.sg.RESULTS_DIR / "to-1.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "timeout")
        self.assertIsNone(res["exit_code"])

    def test_truncation_and_preview_limits(self) -> None:
        py = sys.executable
        cmd = f'{py} -c \'import sys; sys.stdout.write("A"*70000); sys.stderr.write("B"*70000)\''
        qf = self._enqueue("trunc-1", json.dumps({"cmd": cmd, "timeout": 15}))
        self.sg.process_request_file(qf)

        res = json.loads((self.sg.RESULTS_DIR / "trunc-1.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["truncated"])
        self.assertEqual(res["stdout_bytes"], 70000)
        self.assertEqual(res["stderr_bytes"], 70000)
        self.assertEqual(len(res["stdout"].encode("utf-8")), 65536)
        self.assertEqual(len(res["stderr"].encode("utf-8")), 65536)

        audit_file = self.sg.AUDIT_DIR / self.sg._today_audit_filename()
        rec = json.loads(audit_file.read_text(encoding="utf-8").strip())
        self.assertEqual(len(rec["stdout_preview"].encode("utf-8")), 8192)
        self.assertEqual(len(rec["stderr_preview"].encode("utf-8")), 8192)
        self.assertEqual(rec["stdout_sha256"], hashlib.sha256(b"A" * 70000).hexdigest())

    def test_invalid_json_handled_and_removed(self) -> None:
        qf = self._enqueue("bad-json", "{not valid json")
        self.sg.process_request_file(qf)

        self.assertFalse(qf.exists())
        res = json.loads((self.sg.RESULTS_DIR / "bad-json.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "error")

    def test_ignore_tmp_files_in_queue(self) -> None:
        (self.sg.QUEUE_DIR / "pending.json.tmp").write_text("{}", encoding="utf-8")
        (self.sg.QUEUE_DIR / ".hidden.json").write_text("{}", encoding="utf-8")
        (self.sg.QUEUE_DIR / "real.json").write_text("{}", encoding="utf-8")
        listed = self.sg.list_queue_files()
        self.assertEqual([p.name for p in listed], ["real.json"])

    def test_cleanup_retention_compression_and_size_cap(self) -> None:
        now = time.time()

        # Results older than 24h deleted; fresh kept
        old_res = self.sg.RESULTS_DIR / "old.json"
        old_res.write_text("{}", encoding="utf-8")
        os.utime(old_res, (now - 25 * 3600, now - 25 * 3600))

        fresh_res = self.sg.RESULTS_DIR / "fresh.json"
        fresh_res.write_text("{}", encoding="utf-8")

        # Today's audit log kept uncompressed
        today_audit = self.sg.AUDIT_DIR / self.sg._today_audit_filename()
        today_audit.write_text('{"id":"today"}\n', encoding="utf-8")

        # Yesterday's audit log compressed to .jsonl.gz
        yest_audit = self.sg.AUDIT_DIR / "2020-01-02.jsonl"
        yest_audit.write_text('{"id":"yest"}\n', encoding="utf-8")
        os.utime(yest_audit, (now - 2 * 86400, now - 2 * 86400))

        # Ancient (>30d) audit log deleted
        ancient_audit = self.sg.AUDIT_DIR / "2020-01-01.jsonl.gz"
        ancient_audit.write_bytes(gzip.compress(b'{"id":"old"}\n'))
        os.utime(ancient_audit, (now - 35 * 86400, now - 35 * 86400))

        self.sg.run_cleanup()

        self.assertFalse(old_res.exists())
        self.assertTrue(fresh_res.exists())
        self.assertTrue(today_audit.exists())
        self.assertFalse(yest_audit.exists())
        self.assertTrue((self.sg.AUDIT_DIR / "2020-01-02.jsonl.gz").exists())
        self.assertFalse(ancient_audit.exists())

        # Size cap eviction preserves today's log and evicts oldest first
        self.sg.AUDIT_MAX_TOTAL_BYTES = 200
        a1 = self.sg.AUDIT_DIR / "2020-01-03.jsonl.gz"
        a2 = self.sg.AUDIT_DIR / "2020-01-04.jsonl.gz"
        a1.write_bytes(b"x" * 150)
        a2.write_bytes(b"y" * 150)
        os.utime(a1, (now - 5 * 86400, now - 5 * 86400))
        os.utime(a2, (now - 1 * 86400, now - 1 * 86400))

        self.sg.run_cleanup()
        self.assertTrue(today_audit.exists())
        self.assertFalse(a1.exists())
        self.assertTrue(a2.exists())


if __name__ == "__main__":
    unittest.main()
