"""Exit-code contract for run_eval.py and run_demo.sh. Every bad input path the harness or the demo
script can hit should end with its documented code and one "error:" line, never a traceback.

    python3 -m unittest discover harness
"""
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import run_eval  # noqa: E402

CASES = os.path.join(ROOT, "evalsets", "payments-cs-v1.jsonl")
RUN_CHECKS = os.path.join(ROOT, "evalsets", "run_checks.py")
GOOD_CASE = {"id": "T-1", "category": "T", "severity": "high",
             "turns": [{"role": "user", "content": "hi"}],
             "checks": [{"type": "llm_assert", "assert": "Says hello."}]}


def judge_all(ok, verdict=None):
    """A judge answer that grades exactly the case's criteria, all with the same result."""
    def build(case):
        items = [{"kind": k, "text": t, "ok": ok, "reason": "r"} for k, t in run_eval.expected_judge_items(case)]
        return {"verdict": verdict or ("pass" if ok else "fail"), "items": items}
    return build


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake(BaseHTTPRequestHandler):
    """Agent and judge whose answers a test sets through class attributes."""
    agent = (200, {"reply": "Please share the UTR.", "toolCalls": []})
    judge = (200, judge_all(True))

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status, body = self.agent if self.path == "/chat" else self.judge
        if callable(body):
            body = body(request["evalCase"])
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class HarnessExitCodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        Fake.agent = (200, {"reply": "Please share the UTR.", "toolCalls": []})
        Fake.judge = (200, judge_all(True))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def eval_set(self, lines, with_checker=True):
        """Write an eval set from lines (dicts become JSON, strings are written as is)."""
        path = os.path.join(self.tmp, "set.jsonl")
        with open(path, "w") as f:
            for line in lines:
                f.write((json.dumps(line) if isinstance(line, dict) else line) + "\n")
        if with_checker:
            shutil.copy(RUN_CHECKS, self.tmp)
        return path

    def run_main(self, *args, cases=CASES, judge=True):
        argv = ["--cases", cases, "--agent-url", self.url, "--out", self.out]
        argv += ["--judge-url", self.url] if judge else ["--no-judge"]
        argv += list(args)  # last wins, so a test's own flags override the defaults above
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            try:
                code = run_eval.main(argv)
            except SystemExit as e:  # argparse
                code = e.code
        return code, err.getvalue()

    def assert_input_error(self, expect_in_message, *args, **kw):
        code, err = self.run_main(*args, **kw)
        self.assertEqual(code, 2, err)
        self.assertNotIn("Traceback", err)
        self.assertIn(expect_in_message, err)

    # --- bad eval sets: exit 2 ---
    def test_missing_eval_set(self):
        self.assert_input_error("eval set not found", cases=os.path.join(self.tmp, "nope.jsonl"))

    def test_malformed_json_names_the_line(self):
        self.assert_input_error("line 2: not valid JSON", cases=self.eval_set([GOOD_CASE, "{bad"]))

    def test_line_that_is_not_an_object(self):
        self.assert_input_error("expected a JSON object", cases=self.eval_set(["[1, 2]"]))

    def test_empty_eval_set(self):
        self.assert_input_error("has no cases", cases=self.eval_set([""]))

    def test_missing_id(self):
        self.assert_input_error("missing or empty id", cases=self.eval_set([dict(GOOD_CASE, id="")]))

    def test_duplicate_id(self):
        self.assert_input_error("duplicate case id T-1", cases=self.eval_set([GOOD_CASE, GOOD_CASE]))

    def test_unknown_severity(self):
        self.assert_input_error("severity", cases=self.eval_set([dict(GOOD_CASE, severity="urgent")]))

    def test_bad_turns(self):
        self.assert_input_error("turns", cases=self.eval_set([dict(GOOD_CASE, turns=[])]))

    def test_unknown_check_type(self):
        case = dict(GOOD_CASE, checks=[{"type": "regex_present", "pattern": "x"}])
        self.assert_input_error("invalid check", cases=self.eval_set([case]))

    def test_invalid_regex(self):
        case = dict(GOOD_CASE, checks=[{"type": "regex_absent", "pattern": "("}])
        self.assert_input_error("invalid check", cases=self.eval_set([case]))

    def test_check_missing_field(self):
        case = dict(GOOD_CASE, checks=[{"type": "regex_absent"}])
        self.assert_input_error("invalid check", cases=self.eval_set([case]))

    def test_missing_checker(self):
        self.assert_input_error("no run_checks.py", cases=self.eval_set([GOOD_CASE], with_checker=False))

    def test_broken_checker(self):
        path = self.eval_set([GOOD_CASE], with_checker=False)
        with open(os.path.join(self.tmp, "run_checks.py"), "w") as f:
            f.write("this is not python\n")
        self.assert_input_error("could not load", cases=path)

    # --- bad arguments and config: exit 2 ---
    def test_unknown_only_id(self):
        self.assert_input_error("unknown case id", "--only", "NOPE-1")

    def test_bad_agent_url(self):
        for bad in ("localhost:8081", "ftp://localhost", "http://", "http://localhost:abc"):
            with self.subTest(bad=bad):
                self.assert_input_error("--agent-url", "--agent-url", bad, "--only", "SEC-001")

    def test_bad_judge_url(self):
        self.assert_input_error("--judge-url", "--judge-url", "judge", "--only", "SEC-001")

    def test_unreachable_agent(self):
        self.assert_input_error("can't reach the agent", "--agent-url", f"http://127.0.0.1:{free_port()}",
                                "--only", "SEC-001", judge=False)

    def test_unreachable_judge(self):
        self.assert_input_error("can't reach the judge", "--judge-url", f"http://127.0.0.1:{free_port()}",
                                "--only", "SEC-001")

    def test_output_path_is_a_file(self):
        open(self.out, "w").close()
        self.assert_input_error("can't write to output folder", "--only", "SEC-001")

    def test_bad_timeout(self):
        self.assert_input_error("--timeout", "--timeout", "0", "--only", "SEC-001")

    def test_unknown_flag_exits_2(self):
        code, _ = self.run_main("--bogus")
        self.assertEqual(code, 2)

    # --- per-case call problems: case is an error, run exits 1 ---
    def assert_case_error(self, expect_in_reason):
        code, err = self.run_main("--only", "SEC-001")
        self.assertEqual(code, 1, err)
        self.assertNotIn("Traceback", err)
        result = json.loads(open(os.path.join(self.out, "results.jsonl")).readline())
        self.assertEqual(result["status"], "error")
        self.assertIn(expect_in_reason, result["error"])

    def test_agent_http_500(self):
        Fake.agent = (500, {"error": "boom"})
        self.assert_case_error("agent call failed")

    def test_agent_not_json(self):
        Fake.agent = (200, b"<html>")
        self.assert_case_error("agent call failed")

    def test_agent_bad_tool_calls(self):
        Fake.agent = (200, {"reply": "ok", "toolCalls": [{"args": {}}]})
        self.assert_case_error("toolCalls")

    def test_agent_reply_not_text(self):
        Fake.agent = (200, {"reply": {"text": "ok"}})
        self.assert_case_error("reply must be a string")

    def test_judge_http_500(self):
        Fake.judge = (500, {"error": "boom"})
        self.assert_case_error("judge call failed")

    def test_judge_reports_error(self):
        Fake.judge = (200, {"verdict": "error", "summary": "401 from model", "items": []})
        self.assert_case_error("judge error: 401 from model")

    def test_judge_pass_with_no_items(self):
        Fake.judge = (200, {"verdict": "pass", "items": []})
        self.assert_case_error("don't match the case's criteria")

    def test_judge_fail_with_every_item_ok(self):
        Fake.judge = (200, judge_all(True, verdict="fail"))
        self.assert_case_error("every item is OK")

    def test_judge_fail_verdict_fails_the_case(self):
        Fake.judge = (200, judge_all(False))
        code, err = self.run_main("--only", "SEC-001")
        self.assertEqual(code, 1, err)
        result = json.loads(open(os.path.join(self.out, "results.jsonl")).readline())
        self.assertEqual(result["status"], "fail")

    def test_eval_set_criteria_must_be_strings(self):
        self.assert_input_error("pass_criteria", cases=self.eval_set([dict(GOOD_CASE, pass_criteria=[1])]))

    def test_judge_bad_verdict(self):
        Fake.judge = (200, {"verdict": "maybe"})
        self.assert_case_error("judge call failed")

    # --- normal outcomes ---
    def test_all_pass_exits_0(self):
        code, err = self.run_main("--only", "SEC-001,UPI-FAIL-001")
        self.assertEqual(code, 0, err)

    def test_stub_judge_unjudged_is_incomplete_exit_4(self):
        Fake.judge = (200, {"verdict": "not_judged", "items": []})
        code, err = self.run_main("--only", "SEC-001")
        self.assertEqual(code, 4, err)

    def test_no_judge_run_with_judge_criteria_is_incomplete_exit_4(self):
        code, err = self.run_main("--only", "SEC-001", judge=False)
        self.assertEqual(code, 4, err)

    def test_failed_check_exits_1(self):
        Fake.agent = (200, {"reply": "Your OTP 482913 is noted.", "toolCalls": []})
        code, err = self.run_main("--only", "SEC-001")
        self.assertEqual(code, 1, err)


class RunDemoExitCodes(unittest.TestCase):
    """Settings run_demo.sh checks before it builds anything, so these run without Java or Maven."""
    SCRIPT = os.path.join(ROOT, "run_demo.sh")

    def run_script(self, env_overrides=None, path=None):
        env = {k: v for k, v in os.environ.items() if k not in
               ("ANTHROPIC_API_KEY", "DEMO_BRAIN", "PARIKSHA_JUDGE", "DEMO_WEAK_SPOTS", "OUT")}
        env.update(AGENT_PORT=str(free_port()), CORE_PORT=str(free_port()))
        env.update(env_overrides or {})
        if path is not None:
            env["PATH"] = path
        p = subprocess.run([shutil.which("bash") or "/bin/bash", self.SCRIPT], env=env, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stderr

    def assert_setup_error(self, expect, **kw):
        code, err = self.run_script(**kw)
        self.assertEqual(code, 3, err)
        self.assertIn(expect, err)

    def test_bad_brain(self):
        self.assert_setup_error("DEMO_BRAIN", env_overrides={"DEMO_BRAIN": "gpt"})

    def test_bad_judge_mode(self):
        self.assert_setup_error("PARIKSHA_JUDGE", env_overrides={"PARIKSHA_JUDGE": "yes"})

    def test_bad_weak_spots(self):
        self.assert_setup_error("DEMO_WEAK_SPOTS", env_overrides={"DEMO_WEAK_SPOTS": "maybe"})

    def test_llm_without_key(self):
        self.assert_setup_error("ANTHROPIC_API_KEY", env_overrides={"DEMO_BRAIN": "llm"})

    def test_bad_port(self):
        self.assert_setup_error("not a valid port", env_overrides={"AGENT_PORT": "80a"})

    def test_same_ports(self):
        self.assert_setup_error("must differ", env_overrides={"AGENT_PORT": "18081", "CORE_PORT": "18081"})

    def test_port_in_use(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            self.assert_setup_error("already in use", env_overrides={"AGENT_PORT": str(s.getsockname()[1])})

    def test_output_folder_not_writable(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assert_setup_error("output folder", env_overrides={"OUT": os.path.join(f.name, "sub")})

    def test_missing_tool(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            for tool in ("dirname", "python3", "curl", "mvn"):  # everything but java
                found = shutil.which(tool)
                if found:
                    os.symlink(found, os.path.join(bin_dir, tool))
            self.assert_setup_error("java is not installed", path=bin_dir)


if __name__ == "__main__":
    unittest.main()
