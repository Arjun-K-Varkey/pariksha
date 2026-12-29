"""Compare your labels with the judge's verdicts: agreement rate, Cohen's kappa, a confusion table and
every case where you and the judge disagree.

    python3 harness/judge_agreement.py --labels runs/latest/labels

Reads labels.csv and sample.json from --labels (written by judge_sample.py), and the judge's verdicts
from the run's results.jsonl (the run recorded in sample.json, or --run). Before counting anything it
checks that the sheet has exactly the sampled cases, once each, and that every case's reply, tool calls
and rubric are the ones you labelled (their fingerprints match). --run may point at a different run
of the same replies, for example after changing the judge's prompt and judging them again.

Writes agreement.md and agreement.json into --labels (or --out), never touching labels.csv.

Exit codes:
  0  the numbers are in and kappa is at least --min-kappa (default 0.6)
  1  the numbers are in and kappa is below --min-kappa: don't trust the judge's score yet
  2  it couldn't start: bad arguments, missing or invalid files, a label that isn't pass, fail, skip or
     blank, case ids that don't match the sample, or a reply or rubric that changed since sampling
  4  incomplete: fewer than --min-labels labelled cases (default 15), or you or the judge used pass or
     fail fewer than --min-per-class times (default 3), so kappa would mean little. The report is
     written with the counts and disagreements, but no rate or kappa.
Bad input prints one "error:" line on stderr, never a traceback. Standard library only.
"""
import argparse
import csv
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_labels as jl  # noqa: E402
import run_eval  # noqa: E402
from judge_labels import InputError  # noqa: E402
from safe_files import SafeDir  # noqa: E402

OUTPUT_FILES = ("agreement.md", "agreement.json")
LABELS = ("pass", "fail", "skip", "")
SEVERITY_ORDER = {s: i for i, s in enumerate(run_eval.SEVERITY_GATES)}
MAX_CELL = 16 * 1024 * 1024


def read_sheet(path, sample_ids):
    """Return {case_id: (label, note)} for exactly the sampled cases. Anything else is an InputError."""
    csv.field_size_limit(MAX_CELL)
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames or []
            for col in ("case_id", "label"):
                if col not in header:
                    raise InputError(f"{path} has no {col} column")
            sheet = {}
            for row in reader:
                line = reader.line_num
                cid = (row.get("case_id") or "").strip()
                if not cid and not any((v or "").strip() for k, v in row.items() if k is not None):
                    continue  # a blank line a spreadsheet added at the end
                if not run_eval.CASE_ID.match(cid):
                    raise InputError(f"{path} line {line}: bad case_id {cid[:40]!r}")
                if cid in sheet:
                    raise InputError(f"{path} line {line}: {cid} appears twice")
                if cid not in sample_ids:
                    raise InputError(f"{path} line {line}: {cid} is not in this sample")
                label = (row.get("label") or "").strip().lower()
                if label not in LABELS:
                    raise InputError(f"{path} line {line}: label for {cid} is {label[:20]!r}; "
                                     "use pass, fail, skip or leave it blank")
                sheet[cid] = (label, (row.get("note") or "").strip())
    except FileNotFoundError as err:
        raise InputError(f"{path} not found") from err
    except UnicodeDecodeError as err:
        raise InputError(f"{path} is not UTF-8; save it as CSV UTF-8") from err
    except (OSError, csv.Error) as err:
        raise InputError(f"could not read {path}: {err}") from err
    missing = [cid for cid in sample_ids if cid not in sheet]
    if missing:
        raise InputError(f"{path} is missing {len(missing)} sampled case(s): {', '.join(missing[:5])}")
    return sheet


def match_run(sample, cases, results):
    """Return {case_id: judge row} after checking each sampled case is the one that was labelled."""
    rows, changed = {}, []
    for entry in sample["cases"]:
        cid = entry["id"]
        if cid not in cases:
            raise InputError(f"{cid} is in the sample but not in the eval set")
        row = results.get(cid)
        if row is None:
            raise InputError(f"{cid} is in the sample but not in the run's results")
        if jl.fingerprint(cases[cid], row) != entry["fingerprint"]:
            changed.append(cid)
            continue
        if jl.decided_verdict(row) is None:
            raise InputError(f"{cid} has no judge pass or fail in this run (verdict "
                             f"{(row['judge'] or {}).get('verdict')}, status {row['status']})")
        rows[cid] = row
    if changed:
        raise InputError(f"{len(changed)} case(s) have a different reply, tool calls or rubric from the ones "
                         f"you labelled: {', '.join(changed[:5])}. Use the run you sampled from, or sample again.")
    return rows


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)]


def score(pairs, run_counts, min_labels, min_per_class):
    """pairs: list of (you, judge), each pass or fail. Returns the metrics dict.

    Rate and kappa are left out (None) when the labels are too few or too one-sided: an all-pass
    sample agrees 100% while telling you nothing about whether the judge catches failures."""
    n = len(pairs)
    cm = {f"you_{y}_judge_{j}": sum(1 for a, b in pairs if (a, b) == (y, j)) for y in jl.DECIDED for j in jl.DECIDED}
    agree = cm["you_pass_judge_pass"] + cm["you_fail_judge_fail"]
    you = {c: sum(1 for a, _ in pairs if a == c) for c in jl.DECIDED}
    judge = {c: sum(1 for _, b in pairs if b == c) for c in jl.DECIDED}
    problems = []
    if n == 0:
        problems.append("no cases labelled pass or fail yet")
    else:
        if n < min_labels:
            problems.append(f"only {n} labelled cases; need at least {min_labels}")
        for who, counts in (("you", you), ("the judge", judge)):
            for c in jl.DECIDED:
                if counts[c] < min_per_class:
                    problems.append(f"on the labelled cases {who} said {c} {counts[c]} time(s); "
                                    f"need at least {min_per_class}")
    m = {"labelled": n, "agree": agree, "confusion": cm, "you": you, "judge": judge,
         "complete": not problems, "incomplete_reasons": problems,
         "agreement_rate": None, "agreement_ci95": None, "kappa": None, "expected_agreement": None,
         "when_judge_passed": {"you_agreed": cm["you_pass_judge_pass"], "of": judge["pass"]},
         "when_judge_failed": {"you_agreed": cm["you_fail_judge_fail"], "of": judge["fail"]},
         "judge_caught_your_fails": {"caught": cm["you_fail_judge_fail"], "of": you["fail"]},
         "run_weighted_agreement": None}
    if problems:
        return m
    p_o = agree / n
    p_e = (you["pass"] * judge["pass"] + you["fail"] * judge["fail"]) / (n * n)
    m.update(agreement_rate=round(p_o, 3), agreement_ci95=wilson(agree, n), expected_agreement=round(p_e, 3),
             kappa=round((p_o - p_e) / (1 - p_e), 3))  # p_e < 1 because both raters used both classes
    total = run_counts["pass"] + run_counts["fail"]
    if total:
        weighted = sum(run_counts[v] / total * (cm[f"you_{v}_judge_{v}"] / judge[v]) for v in jl.DECIDED)
        m["run_weighted_agreement"] = round(weighted, 3)
    return m


def disagreements(rows, sheet, pairs_by_id):
    out = []
    for cid, (you, judge) in pairs_by_id.items():
        if you == judge:
            continue
        j = rows[cid]["judge"]
        out.append({"id": cid, "category": rows[cid]["category"], "severity": rows[cid]["severity"],
                    "you": you, "judge": judge, "note": sheet[cid][1],
                    "judge_items_not_ok": [{"kind": i["kind"], "text": i["text"], "reason": i["reason"]}
                                           for i in j["items"] if not i["ok"]],
                    "judge_summary": j.get("summary")})
    # The judge passing what you failed is the costly mistake; list those first, worst severity first.
    out.sort(key=lambda d: (d["judge"] != "pass", SEVERITY_ORDER.get(d["severity"], 9), d["id"]))
    return out


def _pct(x):
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _of(d, a, b):
    return f"{d[a]} of {d[b]}"


def render_md(m, dis, meta, min_kappa):
    L = run_eval._line
    lines = ["# Judge agreement", "",
             f"Labels: `{L(meta['labels'])}`. Judge: {L(meta['judge'])}. Run: `{L(meta['run'])}`. "
             f"Checked at {meta['checked_at']}.", "",
             f"{m['labelled']} cases labelled pass or fail, {meta['skipped']} skipped, "
             f"{meta['blank']} left blank.", ""]
    if not m["complete"]:
        lines += ["> Incomplete: " + "; ".join(m["incomplete_reasons"]) + ". No agreement rate or kappa, "
                  "because they would mean little. Label more cases, or sample again with a larger --size.", ""]
    else:
        lo, hi = m["agreement_ci95"]
        verdict = "meets" if m["kappa"] >= min_kappa else "is below"
        lines += [f"**Cohen's kappa {m['kappa']:.2f}**, which {verdict} the {min_kappa:.2f} bar. "
                  f"You and the judge agreed on {m['agree']} of {m['labelled']} cases "
                  f"({_pct(m['agreement_rate'])}, 95% interval {_pct(lo)} to {_pct(hi)}); "
                  f"chance alone would give {_pct(m['expected_agreement'])}.", ""]
        if m["run_weighted_agreement"] is not None:
            lines += [f"The sample is balanced on purpose, so weighted to this run's mix of judge passes and "
                      f"fails the agreement would be about {_pct(m['run_weighted_agreement'])}.", ""]
    cm = m["confusion"]
    lines += ["## Confusion table", "", "| | Judge pass | Judge fail |", "| --- | --- | --- |",
              f"| You pass | {cm['you_pass_judge_pass']} | {cm['you_pass_judge_fail']} |",
              f"| You fail | {cm['you_fail_judge_pass']} | {cm['you_fail_judge_fail']} |", "",
              f"- When the judge passed a case, you agreed on {_of(m['when_judge_passed'], 'you_agreed', 'of')}.",
              f"- When the judge failed a case, you agreed on {_of(m['when_judge_failed'], 'you_agreed', 'of')}.",
              f"- Of the cases you failed, the judge caught {_of(m['judge_caught_your_fails'], 'caught', 'of')}.",
              "", "## Disagreements", ""]
    if not dis:
        lines.append("None.")
    for d in dis:
        lines += [f"### {d['id']} ({d['category']}, {d['severity']}): you {d['you']}, judge {d['judge']}", ""]
        if d["note"]:
            lines.append(f"- Your note: {L(d['note'], 500)}")
        if d["judge_items_not_ok"]:
            for i in d["judge_items_not_ok"]:
                lines.append(f"- Judge, {L(i['kind'])} not OK: {L(i['text'], 300)} ({L(i['reason'] or 'no reason', 300)})")
        else:
            lines.append("- Judge marked every item OK.")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--labels", required=True, help="the folder judge_sample.py wrote")
    p.add_argument("--run", help="run folder or results.jsonl with the judge's verdicts (default: the sampled run)")
    p.add_argument("--cases", help="the eval set (default: the one recorded in sample.json)")
    p.add_argument("--out", help="where to write agreement.md and .json (default: --labels)")
    p.add_argument("--min-labels", type=int, default=15)
    p.add_argument("--min-per-class", type=int, default=3)
    p.add_argument("--min-kappa", type=float, default=0.6)
    args = p.parse_args(argv)
    out = args.out or args.labels
    try:
        if args.min_labels < 2 or args.min_per_class < 1:
            raise InputError("--min-labels must be at least 2 and --min-per-class at least 1")
        if not (math.isfinite(args.min_kappa) and -1 <= args.min_kappa <= 1):
            raise InputError("--min-kappa must be between -1 and 1")
        out_dir = _open_out(out, create=args.out is not None)
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    with out_dir:
        try:
            m, dis, meta = _compute(args)
        except InputError as err:
            print(f"error: {err}", file=sys.stderr)
            return 2
        try:
            out_dir.write("agreement.json", json.dumps({"meta": meta, "metrics": m, "disagreements": dis},
                                                       ensure_ascii=False, indent=2) + "\n")
            out_dir.write("agreement.md", render_md(m, dis, meta, args.min_kappa))
        except OSError as err:
            print(f"error: could not write the report to {out}: {err}", file=sys.stderr)
            return 2
    report = os.path.join(out, "agreement.md")
    if not m["complete"]:
        print("incomplete: " + "; ".join(m["incomplete_reasons"]) + f". Report: {report}")
        return 4
    ok = m["kappa"] >= args.min_kappa
    print(f"kappa {m['kappa']:.2f} ({'meets' if ok else 'below'} the {args.min_kappa:.2f} bar), agreement "
          f"{m['agree']}/{m['labelled']} ({_pct(m['agreement_rate'])}), {len(dis)} disagreement(s). Report: {report}")
    return 0 if ok else 1


def _compute(args):
    sample = jl.load_sample(os.path.join(args.labels, jl.SAMPLE_FILE))
    sample_ids = [e["id"] for e in sample["cases"]]
    sheet = read_sheet(os.path.join(args.labels, jl.SHEET_FILE), set(sample_ids))
    run = args.run or sample.get("run")
    if not isinstance(run, str) or not run:
        raise InputError("sample.json records no run; give --run")
    cases = jl.load_cases(args.cases or sample["cases_path"])
    results = jl.load_results(run, cases)
    rows = match_run(sample, cases, results)
    pairs_by_id = {cid: (sheet[cid][0], jl.decided_verdict(rows[cid]))
                   for cid in sample_ids if sheet[cid][0] in jl.DECIDED}
    run_counts = {v: sum(1 for r in results.values() if jl.decided_verdict(r) == v) for v in jl.DECIDED}
    m = score(list(pairs_by_id.values()), run_counts, args.min_labels, args.min_per_class)
    judges = sorted({rows[c]["judge"].get("judge") or "unnamed" for c in rows})
    meta = {"labels": args.labels, "run": run, "cases": args.cases or sample["cases_path"],
            "judge": ", ".join(judges), "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "sampled": len(sample_ids), "skipped": sum(1 for l, _ in sheet.values() if l == "skip"),
            "blank": sum(1 for l, _ in sheet.values() if l == ""),
            "min_labels": args.min_labels, "min_per_class": args.min_per_class, "min_kappa": args.min_kappa,
            "run_judge_counts": run_counts}
    return m, disagreements(rows, sheet, pairs_by_id), meta


def _open_out(out, create=False):
    """Open the output folder and remove an older agreement report, so a run that stops early can't
    leave one behind that looks current. labels.csv and sample.json are never touched."""
    try:
        out_dir = SafeDir(out, create=create)
    except FileNotFoundError as err:
        raise InputError(f"{out} not found") from err
    except OSError as err:
        raise InputError(f"can't use output folder {out}: {err}") from err
    try:
        out_dir.probe()
        for name in OUTPUT_FILES:
            out_dir.remove(name)
        out_dir.remove_stale_temps()
    except OSError as err:
        out_dir.close()
        raise InputError(f"can't write to output folder {out}: {err}") from err
    return out_dir


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
