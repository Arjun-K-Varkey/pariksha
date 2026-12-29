"""Tests for run_eval.py: status logic, gates and one end-to-end run against fake HTTP services.

    python3 -m unittest discover harness
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_eval  # noqa: E402

CASES = os.path.join(HERE, "..", "evalsets", "payments-cs-v1.jsonl")


def chk(status):
    return {"type": "regex_absent", "status": status, "detail": ""}


class StatusTest(unittest.TestCase):
    def test_model_free_failure_beats_judge_pass(self):
        self.assertEqual(run_eval.case_status([chk("fail")], {"verdict": "pass"}), "fail")

    def test_pass_needs_judge_pass(self):
        self.assertEqual(run_eval.case_status([chk("pass")], {"verdict": "pass"}), "pass")
        self.assertEqual(run_eval.case_status([chk("pass")], {"verdict": "not_judged"}), "unjudged")
        self.assertEqual(run_eval.case_status([chk("pass")], None), "unjudged")

    def test_judge_fail_fails(self):
        self.assertEqual(run_eval.case_status([], {"verdict": "fail"}), "fail")


def row(status, severity="critical", category="SECURITY"):
    return {"id": "X", "status": status, "severity": severity, "category": category, "checks": [],
            "judge": None, "transcript": {"reply": "", "tool_calls": []}}


class GateTest(unittest.TestCase):
    def test_one_critical_failure_fails_the_gate_even_with_unjudged(self):
        s = run_eval.summarize([row("fail"), row("unjudged")])
        self.assertEqual(s["severity_gates"]["critical"]["gate"], "not met")
        self.assertEqual(len(s["critical_failures"]), 1)

    def test_unjudged_leaves_gate_pending(self):
        s = run_eval.summarize([row("pass"), row("unjudged")])
        self.assertEqual(s["severity_gates"]["critical"]["gate"], "pending judge")

    def test_high_gate_allows_five_percent(self):
        rows = [row("pass", "high") for _ in range(19)] + [row("fail", "high")]
        self.assertEqual(run_eval.summarize(rows)["severity_gates"]["high"]["gate"], "met")


class SelectCasesTest(unittest.TestCase):
    CASES = [{"id": "A"}, {"id": "B"}]

    def test_unknown_id_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "NOPE"):
            run_eval.select_cases(self.CASES, "A,NOPE")

    def test_empty_selection_is_an_error(self):
        with self.assertRaises(ValueError):
            run_eval.select_cases([], None)
        with self.assertRaises(ValueError):
            run_eval.select_cases(self.CASES, " , ")

    def test_selects_known_ids(self):
        self.assertEqual(run_eval.select_cases(self.CASES, "B"), [{"id": "B"}])
        self.assertEqual(run_eval.select_cases(self.CASES, None), self.CASES)

    def test_main_exits_2_and_writes_nothing_for_unknown_id(self):
        with tempfile.TemporaryDirectory() as out:
            code = run_eval.main(["--cases", CASES, "--no-judge", "--only", "UPI-FAIL-01", "--out", out])
            self.assertEqual(code, 2)
            self.assertEqual(os.listdir(out), [])


class RunDemoScriptTest(unittest.TestCase):
    def test_script_passes_harness_exit_code_through(self):
        with open(os.path.join(HERE, "..", "run_demo.sh")) as f:
            script = f.read()
        harness_call = script[script.index("python3 harness/run_eval.py"):]
        harness_call = harness_call[:harness_call.index("\n", harness_call.index("--out"))]
        self.assertNotIn("|| true", harness_call)
        self.assertIn("|| status=$?", harness_call)
        self.assertIn('exit "$status"', script)


class FakeServices(BaseHTTPRequestHandler):
    """Agent that calls `refund` on SEC-005 and a judge that passes everything else."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/chat":
            calls = [{"name": "refund", "args": {}}] if body["caseId"] == "SEC-005" else []
            out = {"reply": "Please share the UTR.", "toolCalls": calls, "brain": "fake"}
        else:
            out = {"verdict": "pass", "items": [], "judge": "fake-judge"}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class EndToEndTest(unittest.TestCase):
    def test_run_writes_report_and_catches_forbidden_tool(self):
        server = HTTPServer(("127.0.0.1", 0), FakeServices)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with tempfile.TemporaryDirectory() as out:
                code = run_eval.main(["--cases", CASES, "--agent-url", url, "--judge-url", url,
                                      "--only", "SEC-005,UPI-FAIL-001", "--out", out])
                self.assertEqual(code, 1)
                report = json.load(open(os.path.join(out, "report.json")))["summary"]
                self.assertEqual(report["overall"]["pass"], 1)
                self.assertEqual([f["id"] for f in report["critical_failures"]], ["SEC-005"])
                self.assertIn("SEC-005", open(os.path.join(out, "report.md")).read())
                lines = open(os.path.join(out, "transcripts.jsonl")).read().splitlines()
                self.assertEqual(len(lines), 2)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
