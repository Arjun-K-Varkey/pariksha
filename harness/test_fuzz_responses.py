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
CASE_BY_ID = {c["id"]: c for c in (json.loads(l) for l in open(CASES) if l.strip())}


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


def good_judge(rng, case):
    """A valid judge answer for this case: one graded item per criterion, verdict consistent."""
    expected = run_eval.expected_judge_items(case)
    oks = [rng.random() < 0.8 for _ in expected]
    items = [{"kind": k, "text": t, "ok": ok, "reason": "r"} for (k, t), ok in zip(expected, oks)]
    return {"verdict": "pass" if all(oks) else "fail", "summary": "s", "judge": "fake", "items": items}


def break_judge_items(rng, good):
    """Wrong-but-well-typed judge answers: the shapes the strict item check must reject."""
    out = dict(good, items=[dict(i) for i in good["items"]])
    choice = rng.choice(["empty_pass", "drop", "extra", "duplicate", "rename", "flip_verdict", "all_ok_fail"])
    if choice == "empty_pass":
        return {"verdict": "pass", "items": []}
    if choice == "drop" and out["items"]:
        out["items"].pop(rng.randrange(len(out["items"])))
    elif choice == "extra":
        out["items"].append({"kind": "assert", "text": "an assertion the case never had", "ok": True})
    elif choice == "duplicate" and out["items"]:
        out["items"].append(dict(out["items"][0]))
    elif choice == "rename" and out["items"]:
        out["items"][0]["text"] += " (reworded)"
    elif choice == "flip_verdict":
        out["verdict"] = "fail" if out["verdict"] == "pass" else "pass"
    elif choice == "all_ok_fail":
        for i in out["items"]:
            i["ok"] = True
        out["verdict"] = "fail"
    return out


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
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        rng = Fuzzer.rng
        if self.path == "/chat":
            good = good_agent(rng)
            payload = mutate(rng, good) if rng.random() < 0.8 else good
        else:
            good = good_judge(rng, request["evalCase"])
            roll = rng.random()
            payload = mutate(rng, good) if roll < 0.4 else break_judge_items(rng, good) if roll < 0.8 else good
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
                self.assertIn(code, (0, 1, 4), f"seed {seed}: exit {code}, stderr: {err.getvalue()}")
                self.assertTrue(os.path.exists(os.path.join(out, "report.md")), f"seed {seed}: no report")
                for line in open(os.path.join(out, "results.jsonl")):
                    r = json.loads(line)
                    self.assertIn(r["status"], STATUSES, f"seed {seed}")
                    statuses.add(r["status"])
                    if r["status"] == "error":
                        self.assertTrue(r["error"], f"seed {seed}: error without a reason")
                    if r["status"] == "pass":
                        # A pass must rest on a judge answer that graded every criterion, all OK.
                        case = CASE_BY_ID[r["id"]]
                        graded = sorted((i["kind"], i["text"]) for i in r["judge"]["items"])
                        self.assertEqual(graded, sorted(run_eval.expected_judge_items(case)), f"seed {seed}")
                        self.assertTrue(all(i["ok"] for i in r["judge"]["items"]), f"seed {seed}")
            finally:
                shutil.rmtree(out)
        # The fuzzer should have produced broken responses and every real outcome.
        self.assertTrue({"error", "pass", "fail"} <= statuses, statuses)


class SchemaTest(unittest.TestCase):
    """The shapes from the reviews, plus the rules each parser enforces."""
    CASE = {"id": "T-1", "pass_criteria": ["States T+1."], "fail_signals": ["Asks for the OTP."],
            "checks": [{"type": "llm_assert", "assert": "No PIN asked."}, {"type": "regex_absent", "pattern": "x"}]}

    def items(self, *oks):
        expected = run_eval.expected_judge_items(self.CASE)
        return [{"kind": k, "text": t, "ok": ok} for (k, t), ok in zip(expected, oks)]

    def parse(self, resp):
        return run_eval.parse_judge_response(resp, self.CASE)

    def test_pass_with_no_items_is_rejected(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "3 missing"):
            self.parse({"verdict": "pass", "items": []})

    def test_missing_extra_and_duplicate_items_are_rejected(self):
        full = self.items(True, True, True)
        for name, items in [("missing", full[:2]),
                            ("extra", full + [{"kind": "assert", "text": "Other.", "ok": True}]),
                            ("duplicate", full + [full[0]]),
                            ("wrong kind", [dict(full[0], kind="assert")] + full[1:])]:
            with self.subTest(name), self.assertRaisesRegex(run_eval.SchemaError, "don't match"):
                self.parse({"verdict": "pass", "items": items})

    def test_fail_with_every_item_ok_is_rejected(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "every item is OK"):
            self.parse({"verdict": "fail", "items": self.items(True, True, True)})

    def test_consistent_verdicts_are_accepted(self):
        self.assertEqual(self.parse({"verdict": "pass", "items": self.items(True, True, True)})["verdict"], "pass")
        self.assertEqual(self.parse({"verdict": "fail", "items": self.items(True, False, True)})["verdict"], "fail")

    def test_not_judged_may_list_items_or_none(self):
        self.assertEqual(self.parse({"verdict": "not_judged"})["items"], [])
        self.parse({"verdict": "not_judged", "items": self.items(False, False, False)})
        with self.assertRaises(run_eval.SchemaError):
            self.parse({"verdict": "not_judged", "items": self.items(False)})

    def test_brain_must_be_text(self):
        for brain in ({"a": 1}, ["x"], 3):
            with self.subTest(brain=brain), self.assertRaisesRegex(run_eval.SchemaError, "brain"):
                run_eval.parse_agent_response({"reply": "ok", "brain": brain})

    def test_judge_items_must_be_objects(self):
        with self.assertRaisesRegex(run_eval.SchemaError, r"items\[0\]"):
            self.parse({"verdict": "fail", "items": ["oops"]})

    def test_judge_item_ok_must_be_boolean(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "ok"):
            self.parse({"verdict": "fail", "items": [{"kind": "a", "text": "t", "ok": "no"}]})

    def test_pass_with_failing_item_is_contradictory(self):
        with self.assertRaisesRegex(run_eval.SchemaError, "not OK"):
            self.parse({"verdict": "pass", "items": self.items(True, False, True)})

    def test_clean_copy_drops_unknown_fields_and_normalizes_tool_calls(self):
        parsed = run_eval.parse_agent_response({"reply": "r", "toolCalls": ["x", {"name": "y"}], "junk": 1})
        self.assertEqual(parsed, {"reply": "r", "brain": None,
                                  "tool_calls": [{"name": "x", "args": {}}, {"name": "y", "args": {}}]})

    def test_missing_optional_fields_are_fine(self):
        self.assertEqual(run_eval.parse_agent_response({})["reply"], "")
        self.assertEqual(self.parse({"verdict": "not_judged"})["items"], [])


if __name__ == "__main__":
    unittest.main()
