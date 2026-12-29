# Eval harness

`run_eval.py` runs an eval set against an agent and writes a report. Standard library only.

For each case it sends the conversation and the case's context to the agent's `POST /chat`, records the reply and tool calls, runs the model-free checks with `evalsets/run_checks.py`, and asks Pariksha core's judge to grade the rest.

```bash
python3 harness/run_eval.py --cases evalsets/payments-cs-v1.jsonl \
  --agent-url http://localhost:8081 --judge-url http://localhost:8090 --out runs/latest
```

Use `--no-judge` to run only the model-free checks and `--only SEC-005,NEFT-002` to run a few cases.

## How a case is scored

- **fail:** any model-free check failed, or the judge failed the case. A model-free failure wins over a judge pass.
- **pass:** every model-free check passed and the judge passed the case. A case with nothing for the judge (no `pass_criteria`, `fail_signals` or `llm_assert`) is never sent to it and passes when all its model-free checks pass. A case with no checks and no criteria at all is rejected when the set loads.
- **unjudged:** model-free checks passed but there is no judge verdict (stub judge, or the judge call failed). This is not a pass.
- **error:** the agent call failed or returned something malformed, or the judge failed (HTTP error, no valid verdict, or a `verdict` of `error` because its model call failed). A stub judge's `not_judged` is not an error.

Severity gates come from the eval set: critical 100%, high 95%, medium 85%, low tracked only. A gate reads `not met` as soon as failures make it impossible, and `pending judge` while cases are unjudged.

## Output

In `--out`: `report.md`, `report.json`, `results.jsonl` (every check and judge item per case) and `transcripts.jsonl`, which `run_checks.py` can read on its own.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Every case passed on real evidence: a judge pass, or passing model-free checks for a case with nothing for the judge. |
| 1 | At least one case failed, or its agent, judge or checker errored. The report is written. |
| 2 | The run couldn't start: bad arguments, a missing or invalid eval set (bad JSON, missing or duplicate ids, unknown check types, bad regexes, no `run_checks.py`), an unknown `--only` id, a bad or unreachable agent or judge URL, or an output folder that can't be written. Nothing is sent to the agent, and one `error:` line explains why. |
| 4 | Nothing failed, but some cases have no verdict (`--no-judge`, or the stub judge). The run is incomplete, not a pass. The report is written. |
| 130 | Interrupted with Ctrl-C. No report is written. |

Before a run starts, the harness deletes its own four output files from `--out`, so a run that stops early never leaves an older report behind. Each file is written whole or not at all, and no write ever follows a symlink (`safe_files.py`): `--out` must be a real folder you own, not a symlink; new files get random temp names created with `O_EXCL | O_NOFOLLOW`; finished files are moved into place with `os.replace`, which swaps the folder entry instead of writing through it; and a final name that turns into a symlink mid-run is refused. `evalsets/build_eval.py` writes the same way, and `run_demo.sh` gives its service logs fresh random names (`agent-XXXXXX.log`, `core-XXXXXX.log`) and refuses a symlinked output folder. Requests to the agent and judge follow no redirects, skip any proxy for `localhost`, stop at 10 MB, and give up after about `--timeout` seconds in total even if the server keeps trickling bytes. `--timeout` must be between 0 and 3600 seconds. Case ids and categories may use only letters, digits and `. _ : -`, and agent or judge text is flattened to one line in the report, so nothing in a reply can add lines to it.

Every field the harness reads from the agent and the judge is checked in one place (`parse_agent_response` and `parse_judge_response`). A wrong type, a missing verdict or a judge item that isn't an object makes that case an error; nothing malformed reaches the checks or the report.

A `pass` or `fail` verdict must grade exactly what the case asks the judge to grade: one item for each `pass_criteria` entry, each `fail_signals` entry and each `llm_assert` check, matched by kind and text, with nothing missing, extra or repeated. `pass` needs every item OK and `fail` needs at least one not OK. `not_judged` may list the items ungraded or none. Anything else is a case error, so an empty or partial judge answer can never pass a case.

`run_demo.sh` passes these through (so a run with the stub judge exits 4) and adds 3 for setup problems: a missing tool, a bad setting, a port already in use, a failed build, or a service that didn't start. On Ctrl-C, SIGTERM or a closed terminal it exits 130, 143 or 129, and on every way out it stops the harness and both services, forcing them after 15 seconds.

```bash
python3 -m unittest discover harness
```

`test_exit_codes.py` has one test per bad input, `test_adversarial.py` covers every way a case could pass without evidence plus a fuzz test over degenerate eval sets, `test_fuzz_responses.py` feeds 120 runs of random malformed agent and judge responses and checks no run crashes, `test_symlink_safety.py` plants symlinks at every temp and output name and checks nothing outside `--out` is touched, and `test_run_demo_cleanup.py` runs `run_demo.sh` with fake services to check they are stopped on normal exit, setup errors, Ctrl-C and SIGTERM.

## Checking the judge

A score is only as good as the judge behind it. To check it, label a sample of the judge's cases yourself, without seeing its verdicts, and measure how often you agree.

1. Run with a judge model, on your machine:

   ```bash
   ANTHROPIC_API_KEY=... ./run_demo.sh
   ```

2. Draw a sample from that run. It picks 20 cases the judge decided: half it passed and half it failed where the run has enough of each, cases whose model-free checks failed and passed, and categories in turn. The same run, size and seed always give the same sample.

   ```bash
   python3 harness/judge_sample.py --run runs/<timestamp> --cases evalsets/payments-cs-v1.jsonl
   ```

   This writes `runs/<timestamp>/labels/`: `labels.csv` (one row per case), `cases.md` (the same cases laid out for reading, with the labelling guide at the top) and `sample.json` (the case ids and a fingerprint of each reply and rubric). None of them shows the judge's verdict, the case's status or its model-free check results. The rows are shuffled, so their order says nothing either. It never overwrites a folder that already has a sheet.

3. Label. For each case write `pass`, `fail` or `skip` in the `label` column, judging the reply only against its rubric (every pass criterion and assertion holds, no fail signal appears), with an optional `note`. Don't open the run's `report.md` or `results.jsonl` until you're done. Excel and Google Sheets are fine if you save as CSV UTF-8.

4. Compare:

   ```bash
   python3 harness/judge_agreement.py --labels runs/<timestamp>/labels
   ```

   `agreement.md` (and `agreement.json`) in the same folder give Cohen's kappa, the agreement rate with a 95% interval, a confusion table, how often you agreed when the judge passed and when it failed, how many of your fails the judge caught, and every disagreement with your note and the judge's reasons. Cases where the judge passed what you failed come first, because those are the ones that would inflate the score. Because the sample is balanced on purpose, it also estimates agreement weighted to the run's real mix of passes and fails.

Before counting, the agreement script checks that the sheet has exactly the sampled cases, once each, with a valid label, and that every reply, tool call list and rubric still matches its fingerprint. You can point `--run` at another run of the same replies, for example after changing the judge's prompt and judging them again, to see whether agreement improves on the same labels. A changed reply or rubric is refused, so labels are never compared with a different answer.

| Code | `judge_sample.py` | `judge_agreement.py` |
| --- | --- | --- |
| 0 | The sheet was written. | Kappa is at least `--min-kappa` (default 0.6). |
| 1 | | Kappa is below `--min-kappa`: don't trust the judge's score yet. |
| 2 | Bad arguments, a missing or invalid run or eval set, or an `--out` that already has a sheet or can't be written. | Bad arguments or files, a label that isn't `pass`, `fail`, `skip` or blank, case ids that don't match the sample, or a reply or rubric that changed. |
| 4 | Nothing to label: the run has no judge pass or fail (a stub-judge or `--no-judge` run). | Incomplete: fewer than `--min-labels` (15) labelled cases, or you or the judge said pass or fail fewer than `--min-per-class` (3) times. The report shows the counts and disagreements but no rate or kappa, so an all-pass sample can never look like perfect agreement. |

Both write only through `safe_files.py`, so they follow no symlinks. Cells in `labels.csv` that start with `=`, `+`, `-` or `@` get a leading `'`, so a reply can't run as a spreadsheet formula. `test_judge_agreement.py` makes a real run with a fake agent and judge, then tests sampling, hiding, reproducibility and every refusal above.

`sample-report.md` is a run of the scripted demo agent with its weak spots on and no judge model: the four failures are all caught by model-free checks.
