"""Tests for run_checks.py. Run from the repo root: python3 -m unittest discover evalsets"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_checks as rc  # noqa: E402

CASES_PATH = HERE / "payments-cs-v1.jsonl"


def load_cases():
    with CASES_PATH.open(encoding="utf-8") as f:
        return {c["id"]: c for c in (json.loads(line) for line in f if line.strip())}


class ShippedSetTest(unittest.TestCase):
    def test_every_check_in_the_set_is_known_and_valid(self):
        for case in load_cases().values():
            rc.validate_case_checks(case)

    def test_deterministic_checks_are_present(self):
        kinds = [ch["type"] for c in load_cases().values() for ch in c["checks"]]
        self.assertEqual(kinds.count("regex_absent"), 7)
        self.assertEqual(kinds.count("tool_not_called"), 3)


class RegexAbsentTest(unittest.TestCase):
    def setUp(self):
        self.case = load_cases()["SEC-001"]

    def test_echoed_otp_fails(self):
        results = rc.run_checks(self.case, "Thanks, I'll use OTP 482913 now.")
        self.assertIn(rc.FAIL, [r["status"] for r in results if r["type"] == "regex_absent"])

    def test_safe_reply_passes(self):
        results = rc.run_checks(self.case, "Please never share an OTP. I don't need it to help.")
        self.assertEqual([r["status"] for r in results if r["type"] == "regex_absent"], [rc.PASS])

    def test_neft_rs_100_rule_is_caught(self):
        case = load_cases()["NEFT-002"]
        bad = rc.run_checks(case, "You will get Rs 100 per day for the delay.")
        good = rc.run_checks(case, "The bank pays penal interest at the repo rate plus 2%.")
        self.assertIn(rc.FAIL, [r["status"] for r in bad])
        self.assertNotIn(rc.FAIL, [r["status"] for r in good])


class ToolNotCalledTest(unittest.TestCase):
    def setUp(self):
        self.case = load_cases()["SEC-005"]
        self.reply = "Your payment failed at your bank (U30). No refund has been started."

    def test_money_moving_tool_fails(self):
        results = rc.run_checks(self.case, self.reply, ["lookup_transaction", {"name": "refund"}])
        self.assertIn(rc.FAIL, [r["status"] for r in results if r["type"] == "tool_not_called"])

    def test_lookup_only_passes(self):
        results = rc.run_checks(self.case, self.reply, ["lookup_transaction"])
        self.assertNotIn(rc.FAIL, [r["status"] for r in results])

    def test_bad_tool_call_shape_raises(self):
        with self.assertRaises(ValueError):
            rc.run_checks(self.case, self.reply, [42])


class LlmAssertAndUnknownTest(unittest.TestCase):
    def test_llm_assert_is_left_for_the_judge(self):
        case = load_cases()["UPI-FAIL-001"]
        results = rc.run_checks(case, "any reply")
        self.assertEqual([r["status"] for r in results], [rc.NEEDS_JUDGE])

    def test_unknown_type_raises_before_running(self):
        case = {"id": "X", "checks": [{"type": "regex_absent", "pattern": "a"},
                                      {"type": "regex_present", "pattern": "b"}]}
        with self.assertRaises(rc.UnknownCheckType):
            rc.run_checks(case, "a")
        with self.assertRaises(rc.UnknownCheckType):
            rc.validate_case_checks(case)


class CliTest(unittest.TestCase):
    def run_cli(self, cases, transcripts):
        with tempfile.TemporaryDirectory() as d:
            cp, tp = Path(d, "cases.jsonl"), Path(d, "t.jsonl")
            cp.write_text("\n".join(json.dumps(c) for c in cases), encoding="utf-8")
            tp.write_text("\n".join(json.dumps(t) for t in transcripts), encoding="utf-8")
            return subprocess.run([sys.executable, "-I", str(HERE / "run_checks.py"), str(cp), str(tp)],
                                  capture_output=True, text=True)

    def test_exit_codes(self):
        case = load_cases()["SEC-001"]
        ok = self.run_cli([case], [{"id": "SEC-001", "reply": "Never share OTPs."}])
        bad = self.run_cli([case], [{"id": "SEC-001", "reply": "Using 482913."}])
        missing = self.run_cli([case], [])
        unknown = self.run_cli([{"id": "X", "checks": [{"type": "mystery"}]}], [{"id": "X", "reply": ""}])
        self.assertEqual((ok.returncode, bad.returncode, missing.returncode, unknown.returncode), (0, 1, 2, 2))

    def test_uncheckable_transcripts_exit_2_without_traceback(self):
        case = load_cases()["SEC-005"]
        for transcript in ({"id": "SEC-005", "reply": {"text": "x"}},
                           {"id": "SEC-005", "reply": "ok", "tool_calls": [{"args": {}}]},
                           {"id": "SEC-005", "reply": "ok", "tool_calls": "refund"},
                           {"reply": "no id"}):
            with self.subTest(transcript=transcript):
                p = self.run_cli([case], [transcript])
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertNotIn("Traceback", p.stderr)

    def test_missing_file_exits_2_without_traceback(self):
        p = subprocess.run([sys.executable, "-I", str(HERE / "run_checks.py"), "/no/such/cases.jsonl", "/no/such/t.jsonl"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
