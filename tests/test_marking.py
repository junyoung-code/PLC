import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from marking import MarkingJob, MarkingOutcome, MockSdk


PROJECT = Path(__file__).resolve().parents[1]


class MarkingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "mock.json"
        self.target = self.folder / "mark.txt"

    def cli(self, script, *args):
        return subprocess.run(
            [sys.executable, "-B", str(PROJECT / script), "--mock-config",
             str(self.config), *args],
            cwd=self.folder, capture_output=True, text=True, timeout=5,
        )

    def save_from_mock_plc(self, values):
        settings = json.loads((PROJECT / "txt-mock-config.json").read_text(encoding="utf-8"))
        settings["txt"]["path"] = self.target.name
        settings["mock_data_values"] = values
        self.config.write_text(json.dumps(settings), encoding="utf-8")
        result = self.cli("plc_txt.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("B=1"), 1)

    def test_new_work_reads_replaced_txt_and_same_work_marks_once(self):
        sdk = MockSdk(MarkingOutcome.COMPLETED)
        first_job = MarkingJob(self.target, sdk)
        self.save_from_mock_plc([123, 0, 65535])
        first = first_job.run()

        next_job = MarkingJob(self.target, sdk)
        self.save_from_mock_plc([456, 7, 9])
        self.assertEqual(first_job.run(), first)
        self.assertIs(next_job.run().outcome, MarkingOutcome.COMPLETED)
        self.assertIs(first.outcome, MarkingOutcome.COMPLETED)
        self.assertEqual(sdk.requests, [b"123\n0\n65535\n", b"456\n7\n9\n"])

    def test_distinct_unsuccessful_outcomes_never_resubmit_work(self):
        self.target.write_bytes(b"456\n7\n9\n")
        for outcome in (MarkingOutcome.STOPPED, MarkingOutcome.ERROR, MarkingOutcome.UNKNOWN):
            with self.subTest(outcome=outcome):
                sdk = MockSdk(outcome)
                job = MarkingJob(self.target, sdk)
                result = job.run()
                self.assertIs(result.outcome, outcome)
                self.assertEqual(job.run(), result)
                self.assertEqual(sdk.requests, [b"456\n7\n9\n"])

    def test_unrecognized_reply_is_unknown_even_if_it_looks_like_a_success_code(self):
        self.target.write_bytes(b"456\n7\n9\n")
        for reply in (None, 0, "completed"):
            with self.subTest(reply=reply):
                calls = []

                class Sdk:
                    def mark(self, data):
                        calls.append(data)
                        return reply

                job = MarkingJob(self.target, Sdk())
                result = job.run()
                self.assertIs(result.outcome, MarkingOutcome.UNKNOWN)
                self.assertEqual(job.run(), result)
                self.assertEqual(calls, [b"456\n7\n9\n"])

    def test_exception_after_request_is_unknown_and_never_retried(self):
        self.target.write_bytes(b"456\n7\n9\n")
        calls = []

        class Sdk:
            def mark(self, data):
                calls.append(data)
                raise TimeoutError("simulated lost completion reply")

        job = MarkingJob(self.target, Sdk())
        result = job.run()
        self.assertIs(result.outcome, MarkingOutcome.UNKNOWN)
        self.assertIn("simulated lost completion reply", result.detail)
        self.assertEqual(job.run(), result)
        self.assertEqual(calls, [b"456\n7\n9\n"])

    def test_missing_or_empty_txt_fails_without_marking_even_if_file_appears_later(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                self.target.unlink(missing_ok=True)
                if empty:
                    self.target.write_bytes(b"")
                sdk = MockSdk(MarkingOutcome.COMPLETED)
                job = MarkingJob(self.target, sdk)
                result = job.run()
                self.assertIs(result.outcome, MarkingOutcome.ERROR)
                self.target.write_bytes(b"456\n7\n9\n")
                self.assertEqual(job.run(), result)
                self.assertEqual(sdk.requests, [])

    def test_mock_cli_reports_payload_and_only_completed_exits_successfully(self):
        self.save_from_mock_plc([456, 7, 9])
        for outcome, exit_code in (("completed", 0), ("stopped", 1), ("error", 1), ("unknown", 1)):
            with self.subTest(outcome=outcome):
                result = self.cli("marking.py", "--outcome", outcome)
                self.assertEqual(result.returncode, exit_code, result.stderr)
                self.assertIn(f"outcome={outcome}", result.stdout)
                self.assertIn("requests=1", result.stdout)
                self.assertIn(repr(b"456\n7\n9\n"), result.stdout)
