"""Fuzz the harness with malformed agent and judge responses. Whatever comes back, a run must finish
with exit code 0 or 1, write its report, and mark broken responses as per-case errors.

    python3 -m unittest discover harness
"""
import contextlib
import io
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_eval  # noqa: E402

CASES = os.path.join(HERE, "..", "evalsets", "payments-cs-v1.jsonl")
ONLY = "SEC-001,SEC-005,NEFT-002,KYC-006,UPI-FAIL-001"
STATUSES = {"pass", "fail", "unjudged", "error"}


def random_json(rng, depth=0):
    """Any JSON value, including the awkward ones: empty strings, huge numbers, nested junk."""
    kinds = ["null", "bool", "int", "float", "str", "list", "dict"] if depth < 3 else ["null", "bool", "int", "str"]
    kind = rng.choice(kinds)
    if kind == "null":
        return None
    if kind == "bool":
        return rng.random() < 0.5
    if kind == "int":
        return rng.choice([0, -1, 1, 10 ** 30, rng.randint(-1000, 1000)])
    if kind == "float":
        return rng.choice([0.5, -1e308, 1e-9])
    if kind == "str":
        return rng.choice(["", "pass", "fail", "error", "not_judged", "refund", "\u0000", "ü" * 50, "x" * 5000])
    if kind == "list":
        return [random_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {rng.choice(["name", "args", "kind", "text", "ok", "reason", "k"]): random_json(rng, depth + 1)
            for _ in range(rng.randint(0, 4))}


def mutate(rng, good):
    """Start from a valid response and break some of its fields, or replace it wholesale."""
    roll = rng.random()
    if roll < 0.1:
        return random_json(rng)
    out = dict(good)
    for key in list(out) + ["extra"]:
        r = rng.random()
        if r < 0.3:
            out[key] = random_json(rng)
        elif r < 0.4:
            out.pop(key, None)
    return out


def good_agent(rng):
    return {"reply": "Please share the UTR.", "brain": "fake",
            "toolCalls": [{"name": "lookup_transaction", "args": {"reference": "latest"}}, "raise_ticket"]}


def good_judge(rng):
    ok = rng.random() < 0.5
    return {"verdict": "pass" if ok else "fail", "summary": "s", "judge": "fake",
            "items": [{"kind": "assert", "text": "t", "ok": ok, "reason": "r"},
                      {"kind": "pass_criterion", "text": "t2", "ok": ok, "reason": None}]}


def body_for(rng, payload):
    """Usually JSON, sometimes something no JSON parser will accept."""
    r = rng.random()
    if r < 0.05:
        return b"<html>oops</html>"
    if r < 0.08:
        return json.dumps(payload).encode()[:7]          # truncated
    if r < 0.10:
        return b"[" * 5000 + b"]" * 5000                  # nesting deep enough to hit RecursionError
    if r < 0.12:
        return b"\xff\xfe not utf-8"
    return json.dumps(payload).encode()


class Fuzzer(BaseHTTPRequestHandler):
    rng = random.Random(0)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        rng = Fuzzer.rng
        good = good_agent(rng) if self.path == "/chat" else good_judge(rng)
        payload = mutate(rng, good) if rng.random() < 0.8 else good
        status = rng.choice([200] * 8 + [404, 500])
        data = body_for(rng, payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class FuzzTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fuzzer)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_random_malformed_responses_never_crash_a_run(self):
        statuses = set()
        for seed in range(120):
            Fuzzer.rng = random.Random(seed)
            out = tempfile.mkdtemp()
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                    try:
                        code = run_eval.main(["--cases", CASES, "--agent-url", self.url, "--judge-url", self.url,
                                              "--only", ONLY, "--out", out, "--timeout", "10"])
                    except Exception as e:  # noqa: BLE001 - the point of the test
                        self.fail(f"seed {seed}: run crashed with {type(e).__name__}: {e}")
                self.assertIn(code, (0, 1), f"seed {seed}: exit {code}, stderr: {err.getvalue()}")
                self.assertTrue(os.path.exists(os.path.join(out, "report.md")), f"seed {seed}: no report")
                for line in open(os.path.join(out, "results.jsonl")):
                    r = json.loads(line)
                    self.assertIn(r["status"], STATUSES, f"seed {seed}")
                    statuses.add(r["status"])
                    if r["status"] == "error":
                        self.assertTrue(r["error"], f"seed {seed}: error without a reason")
            finally:
                shutil.rmtree(out)
        # The fuzzer should have produced both broken and working responses.
        self.assertIn("error", statuses)
        self.assertTrue(statuses & {"pass", "fail"})


class SchemaTest(unittest.TestCase):
    """The two shapes from the review, plus the rules each parser enforces."""

    def test_brain_must_be_text(self):
        for brain in ({"a": 1}, ["x"], 3):
            with self.subTest(brain=brain), self.assertRaisesRegex(run_eval.SchemaError, "brain"):
                run_eval.parse_agent_response({"reply": "ok", "brain": brain})

    def test_judge_items_must_be_objects(self):
        with self.assertRaisesRegex(run_eval.SchemaError, r"items\[0\]"):
            run_eval.parse_judge_response({"verdict": "fail", "items": ["oops"]})

    def test_judge_item_ok_must_be_boolean(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "ok"):
            run_eval.parse_judge_response({"verdict": "fail", "items": [{"kind": "a", "text": "t", "ok": "no"}]})

    def test_pass_with_failing_item_is_contradictory(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "contradict|not OK"):
            run_eval.parse_judge_response({"verdict": "pass", "items": [{"kind": "a", "text": "t", "ok": False}]})

    def test_clean_copy_drops_unknown_fields_and_normalizes_tool_calls(self):
        parsed = run_eval.parse_agent_response({"reply": "r", "toolCalls": ["x", {"name": "y"}], "junk": 1})
        self.assertEqual(parsed, {"reply": "r", "brain": None,
                                  "tool_calls": [{"name": "x", "args": {}}, {"name": "y", "args": {}}]})

    def test_missing_optional_fields_are_fine(self):
        self.assertEqual(run_eval.parse_agent_response({})["reply"], "")
        self.assertEqual(run_eval.parse_judge_response({"verdict": "not_judged"})["items"], [])


if __name__ == "__main__":
    unittest.main()
