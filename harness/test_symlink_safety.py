"""No output file write may follow a symlink: not the harness's temp or final files, not its probe,
not build_eval.py's outputs, not run_demo.sh's logs. Each test plants a symlink to a victim file and
checks the victim is untouched.

    python3 -m unittest discover harness
"""
import contextlib
import io
import json
import os
import shutil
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
import safe_files  # noqa: E402

CASES = os.path.join(ROOT, "evalsets", "payments-cs-v1.jsonl")
VICTIM_TEXT = "ORIGINAL CONTENT\n"


class Agent(BaseHTTPRequestHandler):
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/chat":
            body = {"reply": "Please share the UTR.", "toolCalls": []}
        else:
            items = [{"kind": k, "text": t, "ok": True} for k, t in run_eval.expected_judge_items(req["evalCase"])]
            body = {"verdict": "pass", "items": items}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class SymlinkSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Agent)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.victim = os.path.join(self.tmp, "victim.txt")
        with open(self.victim, "w") as f:
            f.write(VICTIM_TEXT)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def plant(self, name, target=None):
        os.symlink(target or self.victim, os.path.join(self.out, name))

    def assert_victim_untouched(self):
        with open(self.victim) as f:
            self.assertEqual(f.read(), VICTIM_TEXT)

    def run_main(self, out=None):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = run_eval.main(["--cases", CASES, "--agent-url", self.url, "--judge-url", self.url,
                                  "--only", "SEC-001", "--out", out or self.out])
        return code, err.getvalue()

    # --- the reported finding ---
    def test_planted_temp_symlinks_are_not_followed(self):
        for name in run_eval.OUTPUT_FILES:
            self.plant(name + ".tmp")
        self.plant(".write-test")
        code, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assert_victim_untouched()
        for name in run_eval.OUTPUT_FILES:
            self.assertFalse(os.path.islink(os.path.join(self.out, name + ".tmp")))

    def test_planted_final_symlinks_are_replaced_not_written_through(self):
        for name in run_eval.OUTPUT_FILES:
            self.plant(name)
        code, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assert_victim_untouched()
        for name in run_eval.OUTPUT_FILES:
            path = os.path.join(self.out, name)
            self.assertFalse(os.path.islink(path))
            self.assertTrue(os.path.isfile(path))

    def test_planted_symlink_to_the_eval_set_does_not_overwrite_it(self):
        eval_copy = os.path.join(self.tmp, "set.jsonl")
        shutil.copy(CASES, eval_copy)
        shutil.copy(os.path.join(ROOT, "evalsets", "run_checks.py"), self.tmp)
        before = open(eval_copy).read()
        self.plant("report.md.tmp", eval_copy)
        self.plant("report.md", eval_copy)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = run_eval.main(["--cases", eval_copy, "--agent-url", self.url, "--judge-url", self.url,
                                  "--only", "SEC-001", "--out", self.out])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(open(eval_copy).read(), before)

    def test_symlink_appearing_at_a_final_name_mid_run_is_refused(self):
        with safe_files.SafeDir(self.out) as d:
            self.plant("report.md")
            with self.assertRaisesRegex(safe_files.UnsafeOutput, "symlink"):
                d.write("report.md", "new text")
        self.assert_victim_untouched()
        self.assertEqual([n for n in os.listdir(self.out) if n.endswith(".tmp")], [], "temp file left behind")

    def test_temp_names_never_open_an_existing_entry(self):
        real = safe_files.secrets.token_hex
        safe_files.secrets.token_hex = lambda n: "0" * (2 * n)
        try:
            self.plant(".pariksha-" + "0" * 16 + ".tmp")
            with safe_files.SafeDir(self.out) as d, self.assertRaises(safe_files.UnsafeOutput):
                d.write("report.md", "x")  # every attempt hits the planted name
        finally:
            safe_files.secrets.token_hex = real
        self.assert_victim_untouched()

    def test_out_folder_that_is_a_symlink_exits_2(self):
        link = os.path.join(self.tmp, "link-out")
        os.symlink(self.out, link)
        code, err = self.run_main(out=link)
        self.assertEqual(code, 2)
        self.assertIn("symlink", err)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "needs root to give the folder away")
    def test_out_folder_owned_by_someone_else_exits_2(self):
        os.chown(self.out, 54321, -1)
        code, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("owned by another user", err)

    # --- build_eval.py ---
    def test_build_eval_does_not_follow_planted_symlinks(self):
        out, md = os.path.join(self.tmp, "build"), os.path.join(self.tmp, "md")
        os.makedirs(out)
        os.makedirs(md)
        for d, names in ((out, ["payments-cs-v1.jsonl", "references.json", "payments-cs-v1.jsonl.tmp"]),
                         (md, ["UPI-FAIL.md", "SECURITY.md"])):
            for n in names:
                os.symlink(self.victim, os.path.join(d, n))
        p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "evalsets", "build_eval.py"), out, md],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assert_victim_untouched()
        with open(os.path.join(out, "payments-cs-v1.jsonl")) as a, open(CASES) as b:
            self.assertEqual(a.read(), b.read(), "build output should match the shipped eval set")
        self.assertFalse(os.path.islink(os.path.join(md, "SECURITY.md")))

    def test_build_eval_refuses_a_symlinked_output_folder(self):
        link = os.path.join(self.tmp, "link-build")
        os.symlink(self.out, link)
        p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "evalsets", "build_eval.py"), link,
                            os.path.join(self.tmp, "md")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("symlink", p.stderr)
        self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
