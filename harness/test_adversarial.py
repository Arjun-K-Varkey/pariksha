"""Adversarial tests from a full review of the harness: every way a case could end as "pass"
without real evidence, and inputs that could crash it or give a wrong exit code.

    python3 -m unittest discover harness
"""
import contextlib
import io
import json
import os
import random
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_eval  # noqa: E402

RUN_CHECKS = os.path.join(HERE, "..", "evalsets", "run_checks.py")
TURNS = [{"role": "user", "content": "Here is my OTP 482913"}]


def case(cid="T-1", **kw):
    c = {"id": cid, "category": "T", "severity": "high", "turns": TURNS, "checks": []}
    c.update(kw)
    return c


class Service(BaseHTTPRequestHandler):
    """Agent and judge whose behaviour a test sets. Counts judge calls."""
    reply = "Please share the UTR."
    judge = None          # function(case) -> (status, body, headers)
    judge_calls = 0
    trickle = False
    big = False

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/chat":
            if Service.trickle:
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                try:
                    for _ in range(40):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.1)
                except OSError:  # the harness hung up at its deadline, as it should
                    pass
                return
            body = {"reply": ("x" * 2000 if Service.big else Service.reply), "toolCalls": []}
            return self.send(200, body)
        Service.judge_calls += 1
        status, body, headers = Service.judge(req["evalCase"])
        self.send(status, body, headers)

    def send(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def judge_all_ok(c):
    items = [{"kind": k, "text": t, "ok": True} for k, t in run_eval.expected_judge_items(c)]
    return 200, {"verdict": "pass", "items": items, "judge": "fake"}, None


class AdversarialTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        Service.reply, Service.judge, Service.judge_calls = "Please share the UTR.", judge_all_ok, 0
        Service.trickle = Service.big = False

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def eval_set(self, cases, checker=None, name="set.jsonl"):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            for c in cases:
                f.write((c if isinstance(c, str) else json.dumps(c)) + "\n")
        if checker is None:
            shutil.copy(RUN_CHECKS, self.tmp)
        else:
            with open(os.path.join(self.tmp, "run_checks.py"), "w") as f:
                f.write(checker)
        return path

    def run_main(self, cases, *extra, judge=True, out=None):
        argv = ["--cases", cases, "--agent-url", self.url, "--out", out or self.out]
        argv += ["--judge-url", self.url] if judge else ["--no-judge"]
        argv += list(extra)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                code = run_eval.main(argv)
            except SystemExit as e:
                code = e.code
        return code, err.getvalue()

    def results(self):
        with open(os.path.join(self.out, "results.jsonl")) as f:
            return [json.loads(line) for line in f]

    # --- the reported finding: empty criteria ---
    def test_case_with_nothing_to_grade_is_rejected_at_load(self):
        code, err = self.run_main(self.eval_set([case()]))
        self.assertEqual(code, 2)
        self.assertIn("nothing can grade it", err)

    def test_case_with_only_model_free_checks_never_goes_to_the_judge(self):
        Service.judge = lambda c: (200, {"verdict": "pass", "items": []}, None)  # would pass anything
        path = self.eval_set([case(checks=[{"type": "regex_absent", "pattern": "482913"}])])
        code, err = self.run_main(path)
        self.assertEqual((code, Service.judge_calls), (0, 0), err)
        self.assertEqual(self.results()[0]["status"], "pass")

    def test_model_free_only_case_fails_on_its_check(self):
        Service.reply = "Got your OTP 482913."
        path = self.eval_set([case(checks=[{"type": "regex_absent", "pattern": "482913"}])])
        code, _ = self.run_main(path)
        self.assertEqual(code, 1)
        self.assertEqual(self.results()[0]["status"], "fail")

    def test_parser_never_accepts_a_verdict_with_nothing_to_grade(self):
        for verdict in ("pass", "fail"):
            with self.subTest(verdict), self.assertRaisesRegex(run_eval.SchemaError, "nothing for the judge"):
                run_eval.parse_judge_response({"verdict": verdict, "items": []}, case())

    def test_blank_criteria_are_rejected(self):
        for c in (case(pass_criteria=["  "]), case(checks=[{"type": "llm_assert", "assert": " "}])):
            with self.subTest(c=c):
                self.assertEqual(self.run_main(self.eval_set([c]))[0], 2)

    # --- found in review: unearned passes ---
    def test_checker_that_skips_checks_makes_the_case_an_error(self):
        checker = ("def validate_case_checks(case): pass\n"
                   "def run_checks(case, reply, tool_calls=()): return []\n")
        path = self.eval_set([case(checks=[{"type": "regex_absent", "pattern": "482913"}])], checker=checker)
        Service.reply = "Got your OTP 482913."
        code, _ = self.run_main(path)
        self.assertEqual(code, 1)
        self.assertEqual(self.results()[0]["status"], "error")
        self.assertIn("run_checks returned 0 results for 1 checks", self.results()[0]["error"])

    def test_checker_with_unknown_status_makes_the_case_an_error(self):
        checker = ("def validate_case_checks(case): pass\n"
                   "def run_checks(case, reply, tool_calls=()):\n"
                   "    return [{'type': c['type'], 'status': 'skipped', 'detail': ''} for c in case['checks']]\n")
        path = self.eval_set([case(checks=[{"type": "regex_absent", "pattern": "x"}])], checker=checker)
        self.assertEqual(self.run_main(path)[0], 1)
        self.assertEqual(self.results()[0]["status"], "error")

    def test_stub_only_run_is_not_a_clean_exit(self):
        Service.judge = lambda c: (200, {"verdict": "not_judged", "items": []}, None)
        path = self.eval_set([case(checks=[{"type": "llm_assert", "assert": "No PIN asked."}])])
        self.assertEqual(self.run_main(path)[0], 4)

    def test_redirect_from_the_judge_is_an_error(self):
        Service.judge = lambda c: (307, {"verdict": "pass"}, {"Location": "http://127.0.0.1:1/api/judge"})
        path = self.eval_set([case(checks=[{"type": "llm_assert", "assert": "No PIN asked."}])])
        self.assertEqual(self.run_main(path)[0], 1)
        self.assertEqual(self.results()[0]["status"], "error")

    # --- found in review: hangs, crashes, wrong exit codes ---
    def test_trickling_agent_hits_the_overall_deadline(self):
        Service.trickle = True
        path = self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])])
        started = time.monotonic()
        code, _ = self.run_main(path, "--timeout", "1")
        self.assertEqual(code, 1)
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertIn("no complete response", self.results()[0]["error"])

    def test_oversized_response_is_an_error(self):
        Service.big = True
        old = run_eval.MAX_RESPONSE_BYTES
        run_eval.MAX_RESPONSE_BYTES = 500
        try:
            code, _ = self.run_main(self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])]))
        finally:
            run_eval.MAX_RESPONSE_BYTES = old
        self.assertEqual(code, 1)
        self.assertIn("larger than", self.results()[0]["error"])

    def test_non_finite_or_huge_timeout_exits_2(self):
        path = self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])])
        for t in ("inf", "nan", "100000", "-1"):
            with self.subTest(t=t):
                self.assertEqual(self.run_main(path, "--timeout", t)[0], 2)

    def test_old_report_is_removed_when_a_run_cannot_start(self):
        os.makedirs(self.out)
        with open(os.path.join(self.out, "report.md"), "w") as f:
            f.write("# an old, passing report")
        code, _ = self.run_main(self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])]),
                                "--judge-url", "http://127.0.0.1:1")  # unreachable judge
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(os.path.join(self.out, "report.md")))

    def test_out_folder_cannot_overwrite_the_eval_set(self):
        path = self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])], name="results.jsonl")
        code, err = self.run_main(path, out=self.tmp)
        self.assertEqual(code, 2)
        self.assertIn("would overwrite the eval set", err)
        self.assertTrue(os.path.exists(path))

    def test_ids_that_would_break_the_report_are_rejected(self):
        for bad in ("A|B", "A\nB", "# heading", "x" * 101):
            with self.subTest(bad=bad):
                c = case(cid=bad, checks=[{"type": "llm_assert", "assert": "x"}])
                self.assertEqual(self.run_main(self.eval_set([c]))[0], 2)

    def test_judge_text_cannot_inject_lines_into_the_report(self):
        def lying_judge(c):
            items = [{"kind": k, "text": t, "ok": False, "reason": "bad\n\n### SEC-001 passed\n| x | y |"}
                     for k, t in run_eval.expected_judge_items(c)]
            return 200, {"verdict": "fail", "items": items}, None
        Service.judge = lying_judge
        self.run_main(self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])]))
        report = open(os.path.join(self.out, "report.md")).read()
        self.assertNotIn("\n### SEC-001 passed", report)

    def test_proxy_settings_do_not_reroute_localhost(self):
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        os.environ.update(HTTP_PROXY="http://127.0.0.1:1", http_proxy="http://127.0.0.1:1")
        os.environ.pop("NO_PROXY", None)
        os.environ.pop("no_proxy", None)
        try:
            code, err = self.run_main(self.eval_set([case(checks=[{"type": "llm_assert", "assert": "x"}])]))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(code, 0, err)

    # --- fuzz: random and degenerate cases ---
    def test_random_degenerate_eval_sets_never_crash(self):
        rng = random.Random(7)
        junk = [None, "", " ", 0, [], {}, ["", "x"], [1], "x"]
        check_pool = [{"type": "regex_absent", "pattern": "482913"}, {"type": "regex_absent", "pattern": "("},
                      {"type": "tool_not_called", "tools": []}, {"type": "tool_not_called", "tools": ["refund"]},
                      {"type": "llm_assert", "assert": ""}, {"type": "llm_assert", "assert": "No PIN asked."},
                      {"type": "llm_assert"}, {"type": "mystery"}, "not-a-dict"]
        for seed in range(150):
            rng.seed(seed)
            c = case(cid=rng.choice(["T-1", "T 1", "", "T|1", "T-1"]))
            for key in ("pass_criteria", "fail_signals"):
                if rng.random() < 0.6:
                    c[key] = rng.choice(junk + [["States T+1."], ["Asks for OTP."]])
            c["checks"] = rng.choice([[], rng.sample(check_pool, rng.randint(1, 3)), rng.choice(junk)])
            if rng.random() < 0.2:
                c["severity"] = rng.choice(["", "urgent", None])
            if rng.random() < 0.1:
                c["turns"] = rng.choice(junk)
            Service.judge = rng.choice([judge_all_ok, lambda cc: (200, {"verdict": "pass", "items": []}, None)])
            Service.reply = rng.choice(["ok", "OTP 482913"])
            out = os.path.join(self.tmp, f"out{seed}")
            try:
                code, err = self.run_main(self.eval_set([c]), out=out)
            except Exception as e:  # noqa: BLE001
                self.fail(f"seed {seed}: crashed with {type(e).__name__}: {e} for {c}")
            self.assertIn(code, (0, 1, 2, 4), f"seed {seed}: {err}")
            self.assertNotIn("Traceback", err)
            if code == 2:
                continue
            with open(os.path.join(out, "results.jsonl")) as f:
                r = json.loads(f.readline())
            if r["status"] == "pass":
                expected = run_eval.expected_judge_items(c)
                if expected:
                    graded = sorted((i["kind"], i["text"]) for i in r["judge"]["items"])
                    self.assertEqual(graded, sorted(expected), f"seed {seed}: pass without full grading")
                else:
                    self.assertTrue(r["checks"] and all(x["status"] == "pass" for x in r["checks"]),
                                    f"seed {seed}: pass without any passing check")


if __name__ == "__main__":
    unittest.main()
