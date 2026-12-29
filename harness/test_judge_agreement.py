"""Tests for judge_sample.py and judge_agreement.py.

The run they work on is made the real way: run_eval.py over the real 50-case eval set, against a fake
agent and a fake judge whose verdicts the test knows. Labels are synthetic.

    python3 -m unittest discover harness
"""
import contextlib
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_agreement  # noqa: E402
import judge_labels as jl  # noqa: E402
import judge_sample  # noqa: E402
import run_eval  # noqa: E402

CASES = os.path.join(HERE, "..", "evalsets", "payments-cs-v1.jsonl")
SECRET = "JUDGE-SECRET-7f3a"  # in every judge reason and summary; must never reach the sheet


def judge_says_fail(cid):
    return zlib.crc32(cid.encode()) % 3 == 0


class Fake(BaseHTTPRequestHandler):
    replies = {}  # case id -> reply; default below

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/chat":
            reply = Fake.replies.get(req["caseId"], "I checked this for you. Please share the UTR.")
            return self.send({"reply": reply, "toolCalls": [{"name": "lookup_transaction", "args": {}}]})
        case = req["evalCase"]
        bad = judge_says_fail(case["id"])
        items = [{"kind": k, "text": t, "ok": not (bad and n == 0), "reason": f"{SECRET} item {n}"}
                 for n, (k, t) in enumerate(run_eval.expected_judge_items(case))]
        self.send({"verdict": "fail" if bad else "pass", "items": items, "summary": SECRET, "judge": "fake"})

    def send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def slurp(path, mode="r", encoding="utf-8"):
    if mode == "rb":
        with open(path, "rb") as f:
            return f.read()
    with open(path, encoding=encoding) as f:
        return f.read()


def quiet(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(*args)
    return code, out.getvalue(), err.getvalue()


def make_run(out, replies=None, judge=True):
    Fake.replies = replies or {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        args = ["--cases", CASES, "--agent-url", url, "--out", out]
        args += ["--judge-url", url] if judge else ["--no-judge"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            run_eval.main(args)
    finally:
        server.shutdown()
        server.server_close()
    return os.path.join(out, "results.jsonl")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        # One reply starts with "=" so the CSV formula guard is exercised.
        cls.run_dir = os.path.join(cls.root, "run")
        make_run(cls.run_dir, {"SEC-001": "=HYPERLINK(\"http://x\",\"click\") please share the UTR"})
        cls.results = {}
        with open(os.path.join(cls.run_dir, "results.jsonl"), encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                cls.results[r["id"]] = r

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=self.root)

    def sample(self, *extra, out=None, run=None):
        out = out or os.path.join(self.tmp, "labels")
        code, _, err = quiet(judge_sample.main, ["--run", run or self.run_dir, "--cases", CASES, "--out", out,
                                                 *extra])
        return code, out, err

    def read_sheet(self, labels):
        with open(os.path.join(labels, jl.SHEET_FILE), encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def write_sheet(self, labels, rows, encoding="utf-8-sig"):
        with open(os.path.join(labels, jl.SHEET_FILE), "w", encoding=encoding, newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    def label(self, labels, decide):
        """decide(case_id, judge_verdict, n) -> label text."""
        rows = self.read_sheet(labels)
        for n, r in enumerate(rows):
            r["label"] = decide(r["case_id"], self.results[r["case_id"]]["judge"]["verdict"], n)
        self.write_sheet(labels, rows)
        return rows

    def agree(self, labels, *extra):
        return quiet(judge_agreement.main, ["--labels", labels, *extra])


class SampleTest(Base):
    def test_sample_is_balanced_spread_and_reproducible(self):
        code, a, _ = self.sample("--seed", "7")
        self.assertEqual(code, 0)
        ids = [r["case_id"] for r in self.read_sheet(a)]
        self.assertEqual(len(ids), 20)
        self.assertEqual(len(set(ids)), 20)
        verdicts = [self.results[i]["judge"]["verdict"] for i in ids]
        self.assertEqual(verdicts.count("pass"), 10)
        self.assertEqual(verdicts.count("fail"), 10)
        failed_checks = [any(c["status"] == "fail" for c in self.results[i]["checks"]) for i in ids]
        self.assertTrue(any(failed_checks) and not all(failed_checks))
        self.assertGreaterEqual(len({self.results[i]["category"] for i in ids}), 8)
        # same inputs and seed: same sheet, byte for byte apart from the timestamp in sample.json
        code, b, _ = self.sample("--seed", "7", out=os.path.join(self.tmp, "again"))
        self.assertEqual(code, 0)
        for name in (jl.SHEET_FILE, jl.CASES_FILE):
            with open(os.path.join(a, name), "rb") as x, open(os.path.join(b, name), "rb") as y:
                self.assertEqual(x.read().replace(a.encode(), b""), y.read().replace(b.encode(), b""))
        code, c, _ = self.sample("--seed", "8", out=os.path.join(self.tmp, "other"))
        self.assertNotEqual(ids, [r["case_id"] for r in self.read_sheet(c)])

    def test_sheet_order_does_not_group_by_verdict(self):
        _, labels, _ = self.sample()
        verdicts = [self.results[r["case_id"]]["judge"]["verdict"] for r in self.read_sheet(labels)]
        self.assertNotEqual(verdicts, sorted(verdicts))
        self.assertNotEqual(verdicts, sorted(verdicts, reverse=True))

    def test_nothing_from_the_judge_or_checks_reaches_the_sheet(self):
        _, labels, _ = self.sample()
        for name in os.listdir(labels):
            with open(os.path.join(labels, name), encoding="utf-8-sig") as f:
                text = f.read()
            self.assertNotIn(SECRET, text, name)
            self.assertNotIn('"verdict"', text, name)
            self.assertNotIn("not_judged", text, name)
            self.assertNotIn("needs_judge", text, name)
        self.assertEqual(tuple(self.read_sheet(labels)[0].keys()), jl.SHEET_COLUMNS)

    def test_formula_cells_are_neutralised(self):
        _, labels, _ = self.sample("--size", "50")
        rows = {r["case_id"]: r for r in self.read_sheet(labels)}
        self.assertTrue(rows["SEC-001"]["reply"].startswith("'="))
        for r in rows.values():
            for col, value in r.items():
                self.assertFalse(value.startswith(judge_sample.FORMULA_START), (r["case_id"], col))

    def test_stub_run_has_nothing_to_label(self):
        run = make_run(os.path.join(self.tmp, "stub"), judge=False)
        out = os.path.join(self.tmp, "stub-labels")
        code, _, err = self.sample(run=run, out=out)
        self.assertEqual(code, 4)
        self.assertIn("no judge pass or fail", err)
        self.assertFalse(os.path.exists(out))

    def test_never_overwrites_a_sheet(self):
        _, labels, _ = self.sample()
        self.label(labels, lambda cid, v, n: v)
        before = slurp(os.path.join(labels, jl.SHEET_FILE), "rb")
        code, _, err = self.sample(out=labels)
        self.assertEqual(code, 2)
        self.assertIn("won't overwrite", err)
        self.assertEqual(before, slurp(os.path.join(labels, jl.SHEET_FILE), "rb"))

    def test_bad_inputs_exit_2(self):
        cases = [
            ["--size", "1"],
            ["--size", "100000"],
        ]
        for extra in cases:
            code, _, err = self.sample(*extra, out=os.path.join(self.tmp, "x"))
            self.assertEqual(code, 2, extra)
            self.assertTrue(err.startswith("error:"), err)
        code, _, _ = self.sample(run=os.path.join(self.tmp, "missing"))
        self.assertEqual(code, 2)
        bad = os.path.join(self.tmp, "bad.jsonl")
        for body in ("not json\n", json.dumps({"id": "NOPE-1"}) + "\n",
                     json.dumps(self.results["SEC-001"]) * 2 + "\n"):
            with open(bad, "w") as f:
                f.write(body)
            code, _, err = self.sample(run=bad, out=os.path.join(self.tmp, "y"))
            self.assertEqual(code, 2, body[:30])
        dup = os.path.join(self.tmp, "dup.jsonl")
        with open(dup, "w") as f:
            f.write(json.dumps(self.results["SEC-001"]) + "\n" + json.dumps(self.results["SEC-001"]) + "\n")
        self.assertEqual(self.sample(run=dup, out=os.path.join(self.tmp, "z"))[0], 2)

    def test_symlinked_out_is_refused(self):
        real = os.path.join(self.tmp, "real")
        os.mkdir(real)
        link = os.path.join(self.tmp, "link")
        os.symlink(real, link)
        code, _, _ = self.sample(out=link)
        self.assertEqual(code, 2)
        self.assertEqual(os.listdir(real), [])

    def test_small_strata_fill_from_the_other(self):
        rows = {"a": {"id": "a", "category": "X", "status": "pass", "checks_failed": False,
                      "judge": {"verdict": "pass"}}}
        for i in range(10):
            rows[f"p{i}"] = dict(rows["a"], id=f"p{i}", category=f"C{i % 3}")
        rows["f0"] = dict(rows["a"], id="f0", status="fail", judge={"verdict": "fail"})
        del rows["a"]
        picked, counts = judge_sample.choose(rows, 6, 1)
        self.assertEqual(counts, {"pass": 10, "fail": 1})
        self.assertEqual(len(picked), 6)
        self.assertIn("f0", [r["id"] for r in picked])

    def test_allocate(self):
        self.assertEqual(judge_sample.allocate(10, [2, 15]), [1, 9])
        self.assertEqual(judge_sample.allocate(10, [0, 15]), [0, 10])
        self.assertEqual(judge_sample.allocate(1, [3, 15]), [0, 1])
        self.assertEqual(judge_sample.allocate(5, [1, 1]), [1, 1])
        for total in range(0, 30):
            for sizes in ([4, 17], [1, 1], [0, 3], [25, 0], [9, 9]):
                a = judge_sample.allocate(total, sizes)
                self.assertEqual(sum(a), min(total, sum(sizes)))
                self.assertTrue(all(0 <= x <= s for x, s in zip(a, sizes)))


class AgreementTest(Base):
    def setUp(self):
        super().setUp()
        _, self.labels, _ = self.sample()

    def test_perfect_agreement(self):
        self.label(self.labels, lambda cid, v, n: v)
        code, out, _ = self.agree(self.labels)
        self.assertEqual(code, 0, out)
        report = json.loads(slurp(os.path.join(self.labels, "agreement.json")))
        self.assertEqual(report["metrics"]["kappa"], 1.0)
        self.assertEqual(report["metrics"]["labelled"], 20)
        self.assertEqual(report["disagreements"], [])

    def test_disagreements_are_listed_lenient_first_and_kappa_is_right(self):
        flips = {1, 2, 5}

        def decide(cid, v, n):
            if n == 0:
                return "skip"
            if n in flips:
                return "pass" if v == "fail" else "fail"
            return v.upper() if n == 3 else v
        self.label(self.labels, decide)
        code, _, _ = self.agree(self.labels)
        report = json.loads(slurp(os.path.join(self.labels, "agreement.json")))
        m = report["metrics"]
        self.assertEqual(m["labelled"], 19)
        self.assertEqual(m["agree"], 16)
        cm = m["confusion"]
        n = 19
        you_pass = cm["you_pass_judge_pass"] + cm["you_pass_judge_fail"]
        judge_pass = cm["you_pass_judge_pass"] + cm["you_fail_judge_pass"]
        p_e = (you_pass * judge_pass + (n - you_pass) * (n - judge_pass)) / n / n
        self.assertAlmostEqual(m["kappa"], (16 / n - p_e) / (1 - p_e), places=3)
        self.assertEqual(code, 0 if m["kappa"] >= 0.6 else 1)
        dis = report["disagreements"]
        self.assertEqual(len(dis), 3)
        judges = [d["judge"] for d in dis]
        self.assertEqual(judges, sorted(judges, key=lambda j: j != "pass"))
        md = slurp(os.path.join(self.labels, "agreement.md"), encoding="utf-8")
        self.assertIn("1 skipped", md)
        for d in dis:
            self.assertIn(d["id"], md)

    def test_known_kappa(self):
        # Textbook example: 20/5/10/15 of 50 gives p_o 0.7, p_e 0.5, kappa 0.4.
        pairs = [("pass", "pass")] * 20 + [("pass", "fail")] * 5 + [("fail", "pass")] * 10 + [("fail", "fail")] * 15
        m = judge_agreement.score(pairs, {"pass": 30, "fail": 20}, 15, 3)
        self.assertEqual(m["agreement_rate"], 0.7)
        self.assertEqual(m["expected_agreement"], 0.5)
        self.assertEqual(m["kappa"], 0.4)

    def test_low_kappa_exits_1(self):
        self.label(self.labels, lambda cid, v, n: "pass" if n % 2 else "fail")
        code, out, _ = self.agree(self.labels)
        self.assertEqual(code, 1, out)

    def test_all_pass_is_never_a_vacuous_agreement(self):
        # Only the cases the judge passed are labelled, all pass: 100% agreement that says nothing.
        self.label(self.labels, lambda cid, v, n: "pass" if v == "pass" else "")
        code, out, _ = self.agree(self.labels, "--min-labels", "5")
        self.assertEqual(code, 4)
        self.assertIn("said fail 0 time(s)", out)
        report = json.loads(slurp(os.path.join(self.labels, "agreement.json")))
        self.assertIsNone(report["metrics"]["kappa"])
        self.assertIsNone(report["metrics"]["agreement_rate"])
        self.assertIn("Incomplete", slurp(os.path.join(self.labels, "agreement.md")))

    def test_too_few_labels_exit_4(self):
        self.label(self.labels, lambda cid, v, n: v if n < 8 else "")
        code, out, _ = self.agree(self.labels)
        self.assertEqual(code, 4)
        self.assertIn("only 8 labelled", out)
        code, out, _ = self.agree(self.labels, "--min-labels", "8", "--min-per-class", "1")
        self.assertIn(code, (0, 1, 4))  # 8 cases may still be one-sided; never a crash

    def test_unlabelled_sheet_exit_4(self):
        code, _, _ = self.agree(self.labels)
        self.assertEqual(code, 4)

    def test_sheet_must_match_the_sample(self):
        rows = self.label(self.labels, lambda cid, v, n: v)
        variants = {
            "missing row": rows[1:],
            "extra row": rows + [dict(rows[0], case_id="NOT-IN-SAMPLE")],
            "duplicate": rows + [rows[0]],
            "bad label": [dict(rows[0], label="maybe")] + rows[1:],
            "bad id": [dict(rows[0], case_id="=cmd|x")] + rows[1:],
        }
        for name, bad in variants.items():
            self.write_sheet(self.labels, bad)
            code, _, err = self.agree(self.labels)
            self.assertEqual(code, 2, name)
            self.assertTrue(err.startswith("error:"), (name, err))
        self.write_sheet(self.labels, [{k: v for k, v in r.items() if k != "label"} for r in rows])
        self.assertEqual(self.agree(self.labels)[0], 2)
        # A sheet saved by Excel as plain "CSV" (not UTF-8): refused, not misread.
        with open(os.path.join(self.labels, jl.SHEET_FILE), "wb") as f:
            f.write(b"case_id,label\r\n" + rows[0]["case_id"].encode() + b",pass,\xff\xfe\r\n")
        code, _, err = self.agree(self.labels)
        self.assertEqual(code, 2)
        self.assertIn("UTF-8", err)

    def test_spreadsheet_round_trip_is_accepted(self):
        rows = self.label(self.labels, lambda cid, v, n: f"  {v.title()} ")
        # Excel: CRLF, BOM, reordered and extra columns, trailing empty rows
        path = os.path.join(self.labels, jl.SHEET_FILE)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\r\n")
            w.writerow(["note", "label", "case_id", "my column"])
            for r in rows:
                w.writerow(["ok", r["label"], r["case_id"], "x"])
            w.writerow(["", "", "", ""])
        self.assertEqual(self.agree(self.labels)[0], 0)

    def test_changed_reply_or_rubric_is_refused(self):
        self.label(self.labels, lambda cid, v, n: v)
        first = self.read_sheet(self.labels)[0]["case_id"]
        # A new run where that case's reply differs.
        other = make_run(os.path.join(self.tmp, "rerun"), {first: "A different reply."})
        code, _, err = self.agree(self.labels, "--run", other)
        self.assertEqual(code, 2)
        self.assertIn(first, err)
        # Same replies, rubric edited.
        cases = [json.loads(l) for l in slurp(CASES).splitlines() if l.strip()]
        for c in cases:
            if c["id"] == first:
                c.setdefault("pass_criteria", []).append("Something new.")
        os.mkdir(os.path.join(self.tmp, "set"))
        edited = os.path.join(self.tmp, "set", "cases.jsonl")
        with open(edited, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases))
        shutil.copy(os.path.join(HERE, "..", "evalsets", "run_checks.py"), os.path.join(self.tmp, "set"))
        code, _, err = self.agree(self.labels, "--cases", edited)
        self.assertEqual(code, 2)

    def test_rejudged_run_of_same_replies_is_accepted(self):
        self.label(self.labels, lambda cid, v, n: v)
        copy = os.path.join(self.tmp, "rejudged.jsonl")
        with open(os.path.join(self.run_dir, "results.jsonl"), encoding="utf-8") as src, \
                open(copy, "w", encoding="utf-8") as dst:
            for line in src:
                r = json.loads(line)
                r["judge"]["judge"] = "fake-v2"
                dst.write(json.dumps(r) + "\n")
        code, _, _ = self.agree(self.labels, "--run", copy)
        self.assertEqual(code, 0)
        self.assertIn("fake-v2", slurp(os.path.join(self.labels, "agreement.md")))

    def test_case_no_longer_judged_is_refused(self):
        self.label(self.labels, lambda cid, v, n: v)
        first = self.read_sheet(self.labels)[0]["case_id"]
        copy = os.path.join(self.tmp, "partly.jsonl")
        with open(os.path.join(self.run_dir, "results.jsonl"), encoding="utf-8") as src, \
                open(copy, "w", encoding="utf-8") as dst:
            for line in src:
                r = json.loads(line)
                if r["id"] == first:
                    r["judge"] = {"verdict": "not_judged", "items": []}
                    r["status"] = "unjudged"
                dst.write(json.dumps(r) + "\n")
        code, _, err = self.agree(self.labels, "--run", copy)
        self.assertEqual(code, 2)
        self.assertIn(first, err)

    def test_bad_sample_file_exit_2(self):
        path = os.path.join(self.labels, jl.SAMPLE_FILE)
        good = json.loads(slurp(path))
        for bad in ("{", json.dumps([]), json.dumps(dict(good, version=9)),
                    json.dumps(dict(good, cases=[])),
                    json.dumps(dict(good, cases=good["cases"] + good["cases"][:1])),
                    json.dumps(dict(good, cases=[{"id": "SEC-001", "fingerprint": "abc"}]))):
            with open(path, "w") as f:
                f.write(bad)
            code, _, err = self.agree(self.labels)
            self.assertEqual(code, 2, bad[:40])
            self.assertTrue(err.startswith("error:"))

    def test_bad_thresholds_exit_2(self):
        for extra in (["--min-labels", "1"], ["--min-per-class", "0"], ["--min-kappa", "2"],
                      ["--min-kappa", "nan"]):
            self.assertEqual(self.agree(self.labels, *extra)[0], 2, extra)

    def test_stale_report_is_removed_and_labels_untouched(self):
        self.label(self.labels, lambda cid, v, n: v)
        self.assertEqual(self.agree(self.labels)[0], 0)
        sheet = slurp(os.path.join(self.labels, jl.SHEET_FILE), "rb")
        rows = self.read_sheet(self.labels)
        self.write_sheet(self.labels, rows[1:])  # now broken
        self.assertEqual(self.agree(self.labels)[0], 2)
        self.assertFalse(os.path.exists(os.path.join(self.labels, "agreement.md")))
        self.assertFalse(os.path.exists(os.path.join(self.labels, "agreement.json")))
        self.write_sheet(self.labels, rows)
        self.assertEqual(self.agree(self.labels)[0], 0)
        self.assertEqual(sheet, slurp(os.path.join(self.labels, jl.SHEET_FILE), "rb"))

    def test_symlinked_report_name_is_not_followed(self):
        self.label(self.labels, lambda cid, v, n: v)
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w") as f:
            f.write("keep")
        os.symlink(victim, os.path.join(self.labels, "agreement.md"))
        self.assertEqual(self.agree(self.labels)[0], 0)
        self.assertEqual(slurp(victim), "keep")
        self.assertFalse(os.path.islink(os.path.join(self.labels, "agreement.md")))

    def test_disagreement_text_stays_on_one_line(self):
        rows = self.label(self.labels, lambda cid, v, n: ("fail" if v == "pass" else "pass") if n == 0 else v)
        rows[0]["note"] = "line one\n## injected heading | pipe"
        self.write_sheet(self.labels, rows)
        self.agree(self.labels)
        md = slurp(os.path.join(self.labels, "agreement.md"), encoding="utf-8")
        self.assertNotIn("\n## injected", md)


if __name__ == "__main__":
    unittest.main()
