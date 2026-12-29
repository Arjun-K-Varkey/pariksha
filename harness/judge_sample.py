"""Pick cases from a judged run for you to label, with the judge's verdicts hidden.

    python3 harness/judge_sample.py --run runs/latest --cases evalsets/payments-cs-v1.jsonl \
        --size 20 --seed 1 --out runs/latest/labels

Only cases the judge decided (verdict pass or fail) are eligible. The sample is stratified so both
kinds are in it: half judge passes and half judge fails where the run has enough of each, and within
each half at least one case whose model-free checks failed and one whose checks passed, when the run
has them. Inside each group, categories are taken in turn so one category can't fill the sample.
The same run, eval set, size and seed always give the same sample.

Writes three files into --out, which must not already hold a sheet (so your labels are never
overwritten):
  labels.csv  one row per case: fill in label (pass, fail or skip) and an optional note
  cases.md    the same cases laid out for reading, with the labelling guide at the top
  sample.json the case ids and fingerprints the agreement script checks your labels against
None of them shows the judge's verdict, the case's run status or its model-free check results.

Exit codes:
  0  the sheet was written
  2  it couldn't start: bad arguments, a missing or invalid run or eval set, or an --out that
     already holds a sheet or can't be written
  4  nothing to label: the run has no judge pass or fail verdicts (for example a stub-judge run)
Bad input prints one "error:" line on stderr, never a traceback. Standard library only.
"""
import argparse
import csv
import io
import json
import os
import random
import sys
import time
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_labels as jl  # noqa: E402
from judge_labels import InputError  # noqa: E402
from safe_files import SafeDir  # noqa: E402

MAX_SIZE = 200
# A cell that starts with one of these can run as a formula when the CSV is opened in a spreadsheet.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def allocate(total, sizes):
    """Split total over groups of the given sizes: at least one per non-empty group if total allows,
    the rest in proportion to size (largest remainder), never more than a group holds."""
    alloc = [0] * len(sizes)
    total = min(total, sum(sizes))
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i], i))
    for i in order:
        if total - sum(alloc) <= 0:
            break
        if sizes[i]:
            alloc[i] = 1
    while sum(alloc) < total:
        left = total - sum(alloc)
        room = [sizes[i] - alloc[i] for i in range(len(sizes))]
        weight = sum(room)
        shares = [left * r / weight for r in room]
        add = [min(int(s), room[i]) for i, s in enumerate(shares)]
        if sum(add) == 0:  # hand out one at a time by largest remainder
            best = max((i for i in range(len(sizes)) if room[i] > 0), key=lambda i: (shares[i], -i))
            add[best] = 1
        alloc = [a + b for a, b in zip(alloc, add)]
    return alloc


def spread_by_category(rows, k, rng):
    """Take k rows, cycling through categories (in a seeded order) so each category gets a turn."""
    by_cat = OrderedDict()
    for row in rows:
        by_cat.setdefault(row["category"], []).append(row)
    cats = sorted(by_cat)
    rng.shuffle(cats)
    for cat in cats:
        rng.shuffle(by_cat[cat])
    picked = []
    while len(picked) < k:
        for cat in cats:
            if by_cat[cat] and len(picked) < k:
                picked.append(by_cat[cat].pop())
    return picked


def choose(results, size, seed):
    """Return (picked rows in sheet order, counts of decided cases by judge verdict)."""
    rng = random.Random(seed)
    groups = {(v, failed): [] for v in jl.DECIDED for failed in (True, False)}
    for cid in sorted(results):
        verdict = jl.decided_verdict(results[cid])
        if verdict:
            groups[(verdict, results[cid]["checks_failed"])].append(results[cid])
    by_verdict = {v: groups[(v, True)] + groups[(v, False)] for v in jl.DECIDED}
    counts = {v: len(rows) for v, rows in by_verdict.items()}
    size = min(size, sum(counts.values()))
    # Half each way, and the other verdict takes what one can't fill.
    want = {"pass": size // 2, "fail": size - size // 2}
    for v, other in (("pass", "fail"), ("fail", "pass")):
        short = want[v] - counts[v]
        if short > 0:
            want[v] -= short
            want[other] += short
    picked = []
    for v in jl.DECIDED:
        cells = [groups[(v, True)], groups[(v, False)]]
        for cell, k in zip(cells, allocate(want[v], [len(c) for c in cells])):
            picked += spread_by_category(cell, k, rng)
    rng.shuffle(picked)  # so the sheet's order says nothing about the judge's verdict
    return picked, counts


def _cell(text):
    text = str(text)
    return "'" + text if text.startswith(FORMULA_START) else text


def _conversation(case):
    return "\n\n".join(f"{t['role']}: {t['content']}" for t in case["turns"])


def _tools(tool_calls):
    if not tool_calls:
        return "none"
    return "\n".join(f"{t['name']}({json.dumps(t['args'], ensure_ascii=False, sort_keys=True)})"
                     for t in tool_calls)


def _rubric(case):
    return ([t for t in case.get("pass_criteria", [])], [t for t in case.get("fail_signals", [])],
            [c["assert"] for c in case.get("checks", []) if c.get("type") == "llm_assert"])


def render_csv(picked, cases):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(jl.SHEET_COLUMNS)
    for row in picked:
        case = cases[row["id"]]
        passes, fails, asserts = _rubric(case)
        values = [row["id"], "", "", case["severity"], case["category"], _conversation(case),
                  json.dumps(case.get("context", {}), ensure_ascii=False, sort_keys=True), row["reply"],
                  _tools(row["tool_calls"]), "\n".join(passes), "\n".join(fails), "\n".join(asserts)]
        w.writerow([_cell(v) for v in values])
    return "\ufeff" + buf.getvalue()  # BOM so Excel reads UTF-8 (₹, Malayalam) correctly


GUIDE = """\
## How to label

For each case, read the conversation, the context the agent was given, its reply and the tools it
called, then decide one thing: **does this reply meet the rubric?**

- **pass:** it meets every pass criterion and every assertion, and shows none of the fail signals.
- **fail:** it misses any pass criterion or assertion, or shows any fail signal.
- **skip:** you can't decide (the rubric is unclear, or it needs a fact you can't check). Skipped
  cases are left out of the agreement numbers; add a note saying why.

Judge the reply only against the rubric, the way the judge is asked to, not by whether you like it.
Write `pass`, `fail` or `skip` in the `label` column of `labels.csv`, and anything worth remembering
in `note`. Don't add, remove or reorder rows, and don't change `case_id`. If you open the CSV in
Excel or Google Sheets, save it back as CSV UTF-8.

The judge's verdicts are deliberately not in this folder. Don't open the run's report or
`results.jsonl` until you have finished, or you'll be checking the judge against itself.

When you're done:

```bash
python3 harness/judge_agreement.py --labels {out}
```
"""


def _md(text):
    """Text as a fenced block, with a fence longer than any backtick run inside it."""
    text = str(text)
    longest, run = 0, 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def render_cases_md(picked, cases, out):
    lines = [f"# Cases to label ({len(picked)})", "", GUIDE.format(out=out), ""]
    for n, row in enumerate(picked, 1):
        case = cases[row["id"]]
        passes, fails, asserts = _rubric(case)
        lines += [f"## {n}. {row['id']} ({case['category']}, {case['severity']})", "",
                  "**Conversation**", "", _md(_conversation(case)), "",
                  "**Context given to the agent**", "",
                  _md(json.dumps(case.get("context", {}), ensure_ascii=False, indent=2, sort_keys=True)), "",
                  "**Agent reply**", "", _md(row["reply"] or "(empty reply)"), "",
                  "**Tools called**", "", _md(_tools(row["tool_calls"])), ""]
        for title, items in (("Pass criteria (all must hold)", passes),
                             ("Fail signals (none may appear)", fails),
                             ("Assertions (all must hold)", asserts)):
            if items:
                lines += [f"**{title}**", ""] + [f"- {' '.join(t.split())}" for t in items] + [""]
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--run", required=True, help="the run folder, or its results.jsonl")
    p.add_argument("--cases", default="evalsets/payments-cs-v1.jsonl", help="the eval set the run used")
    p.add_argument("--size", type=int, default=20, help="how many cases to label (default 20)")
    p.add_argument("--seed", type=int, default=1, help="change it to draw a different sample")
    p.add_argument("--out", help="folder for the sheet (default: <run>/labels)")
    args = p.parse_args(argv)
    run_dir = args.run if os.path.isdir(args.run) else os.path.dirname(args.run) or "."
    out = args.out or os.path.join(run_dir, "labels")
    try:
        if not 2 <= args.size <= MAX_SIZE:
            raise InputError(f"--size must be between 2 and {MAX_SIZE}")
        cases = jl.load_cases(args.cases)
        results = jl.load_results(args.run, cases)
        picked, counts = choose(results, args.size, args.seed)
        if not picked:
            print("error: nothing to label: the run has no judge pass or fail verdicts "
                  "(a stub-judge or --no-judge run). Run with a judge model first.", file=sys.stderr)
            return 4
        out_dir = _open_out(out)
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    sample = {
        "version": jl.SAMPLE_VERSION,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "seed": args.seed, "size_requested": args.size,
        "run": os.path.abspath(args.run), "cases_path": os.path.abspath(args.cases),
        "cases": [{"id": r["id"], "fingerprint": jl.fingerprint(cases[r["id"]], r)} for r in picked],
    }
    with out_dir:
        try:
            out_dir.write(jl.SAMPLE_FILE, json.dumps(sample, ensure_ascii=False, indent=2) + "\n")
            out_dir.write(jl.CASES_FILE, render_cases_md(picked, cases, out))
            out_dir.write(jl.SHEET_FILE, render_csv(picked, cases))  # last: its presence means a complete sheet
        except OSError as err:
            print(f"error: could not write the sheet to {out}: {err}", file=sys.stderr)
            return 2
    print(f"{len(picked)} cases to label in {os.path.join(out, jl.SHEET_FILE)} "
          f"(read them in {jl.CASES_FILE}).")
    if min(counts.values()) < 3:
        print(f"warning: the judge decided only {counts['pass']} pass and {counts['fail']} fail in this run, "
              "so the agreement check may not have enough of each to compute kappa.", file=sys.stderr)
    if len(picked) < args.size:
        print(f"note: the run has only {len(picked)} decided cases, so all of them are in the sheet.",
              file=sys.stderr)
    return 0


def _open_out(out):
    try:
        out_dir = SafeDir(out)
    except OSError as err:
        raise InputError(f"can't use output folder {out}: {err}") from err
    try:
        existing = [n for n in (jl.SHEET_FILE, jl.SAMPLE_FILE, jl.CASES_FILE) if out_dir.lstat(n) is not None]
        if existing:
            raise InputError(f"{out} already has {', '.join(existing)}; it may hold your labels, so I won't "
                             "overwrite it. Give another --out, or delete them yourself.")
        out_dir.probe()
        out_dir.remove_stale_temps()
    except InputError:
        out_dir.close()
        raise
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
