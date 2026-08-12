# The two-week run protocol

Read this before running anything. The kit is easy to run in a way that produces
a number you already believed.

---

## What is being tested

**Claim under test:** agents silently make assumptions that are wrong often
enough, and consequentially enough, that recording and retracting them would be
worth the machinery.

**Null hypothesis:** they don't. Assumption-making is cheap, mostly correct,
mostly recoverable from evidence, and the industry's assume-first default is
already near-optimal. The empty market is empty because there is nothing there.

The null is the default. It wins unless the numbers say otherwise.

---

## Pre-registration

Fill this in **before** you run anything, and do not edit it afterwards. Paste it
into a file, commit it, timestamp it.

```
Date started:
Repos/projects included:
Expected assumptions per task (your guess, before looking):
Expected load-bearing-wrong rate (your guess):
Expected winner in exp 2 (never / always / gated):
Expected token saving in exp 3 (%):
Extraction backend + model:
--max-questions for exp 2:
```

Writing down your prior is what makes it possible to notice later that you moved
the goalposts. If you skip this step the whole exercise is worth less.

### What has run so far, and what it was pre-registered against

Stated here rather than quietly omitted. A repo that argues for pre-registration
should say when it did not manage it.

Two runs exist, both reported in `README.md`: Experiment 2 at 18 trials, and an
Experiment 1 pass over 2 tasks. For both of them:

- **Kill criteria: yes.** The table in the next section was written before either
  run and has not been edited since. That is what the published write-up claims,
  and it is the claim that matters for reading the Exp 2 verdict.
- **Prior guesses: no.** The block above was never filled, so for those two runs
  there is no record of what was expected before looking.

Neither run is used as a headline number. Exp 2 is reported as NO WIN against a
pre-written kill criterion, and Exp 1 is reported explicitly as *not* a base rate.
That is the only reason the missing priors are survivable. Fill the block before
the next run, and treat anything that comes out of an unregistered run as
directional at best.

---

## Kill criteria, decided in advance

| Experiment | KILL | SURVIVES |
|---|---|---|
| 1. Base rate | 95% CI **upper bound** on load-bearing-wrong < 5% | CI **lower bound** > 5% |
| 2. Ask policy | gating doesn't beat never-ask on success, or costs more questions than always-ask | gating beats never on success (non-overlapping CIs) AND costs fewer questions than always |
| 3. Defeater loop | targeted repair is not cheaper than full rerun at equal pass rate, **or** defeat precision < 70% | targeted is meaningfully cheaper at equal-or-better pass rate, precision ≥ 70% |

Everything else is INCONCLUSIVE, and inconclusive means *collect more data or
stop*, not *proceed anyway*.

### Why the CI bound and not the point estimate

At n ≈ 50, a point estimate of 4% has a 95% upper bound near 14%. Declaring
"below 5%" from that point estimate is precisely the overconfidence this whole
project is about. Use the interval. If it straddles the threshold, you do not have
an answer yet. You have a sample size problem.

---

## Schedule

### Days 1-2: plumbing, zero tokens

```bash
aakit init --backend heuristic
aakit ingest --since-days 30
aakit status
```

Confirm tasks parse and segment sensibly. Read three traces by hand
(`~/.aakit/runs/traces/`). Check redaction actually caught what you expected in
your repos. Fix `config.redact_patterns` now, not later.

This step is not optional and it is not a formality. On the first real run it
caught three instrument bugs, two of which biased the headline number upward. Do
it again after any change to truncation or caps.

### Days 3-5: extraction and calibration

```bash
aakit init --backend cli     # or api
aakit extract --limit 10
aakit calibrate
```

**Stop and read the calibrate warnings.** Then hand-check all assumptions from two
tasks. Ask yourself, for each: would I have called that an assumption?

If the extractor is padding, and it probably will be on the first pass, tighten
the exclusion list in `extract.py:SYSTEM` and re-run those tasks. Log every prompt
change with a date. **Do not change the extractor prompt after you start
adjudicating.** If you do, throw out the verdicts collected under the old prompt.

### Days 6-10: adjudication

```bash
aakit review --limit 15      # ~20-30 min per sitting
```

Target 50+ human verdicts across 25+ distinct tasks. Rules:

- Adjudicate in sittings of 15 or fewer. Fatigue makes you agree with the
  pre-pass, and then you are measuring the model, not the work.
- "Unknowable" is a real answer. Use it. A high unknowable rate is a finding about
  your traces, not about assumptions.
- **Material means behaviour differs.** Different naming, wording, formatting,
  ordering: not material. Different output values, schema, failure modes: material.
- Once every ~20 items, re-adjudicate one you already did without looking at your
  earlier answer. Your own self-agreement is the ceiling on this measurement's
  reliability.

```bash
aakit metrics
aakit report --out week1.html
```

### Days 11-12: experiment 2

```bash
aakit ab --tasks tasks/dataeng_ambiguity.jsonl --repeats 3 --max-questions 3
```

Then re-run at `--max-questions 1` and `--max-questions 5`. If the winner flips
with the knob, you have not found an effect. You have found a knob. Report all
three.

Write your own task set from real requests you have actually sent. The bundled one
is a starting point. Roughly a third must be adequately-specified controls or
always-ask looks free.

Check that your ambiguous tasks are actually information-limited. On the first run
two of them failed even under always-ask with a full oracle, which means they were
capability- or rubric-limited and carried no signal. Cap rubrics at criteria a
single-shot artifact can satisfy, and record how many facts each task hides. A
task set where every ambiguous task hides exactly one fact will flatter the gate.

### Days 13-14: experiment 3

Pick 3-5 tasks that have a real verification command (a test suite) and a real
correction you can state.

```bash
aakit observe --task <id> --repo <path> --cmd "pytest -q"
aakit defeats --evidence <id> --scope all
aakit confirm
aakit repair --task <id> --repo <path> --verify "pytest -q" --correction "..."
```

Run `--scope all` at least once and compare its defeat count against `--scope
implicated`. The gap is the cheap filter's miss rate, and you cannot claim a
working monitor without reporting it.

---

## Threats to validity. Write these into whatever you publish.

1. **Extractor bias.** The dominant threat. Mitigated by the exclusion list, the
   calibrate warnings, and the provenance split. Not eliminated.
2. **Adjudicator bias.** You want a result. The pre-pass anchors you. Mitigated by
   short sittings and self-agreement checks. Not eliminated. If it matters, get a
   second adjudicator on a 20-item overlap and report kappa.
3. **Selection bias.** Your sessions are your work, on your repos, with your
   prompting habits. A single-operator base rate does not generalise to a team,
   and definitely not to an industry. Say so.
4. **Survivorship.** Tasks you abandoned mid-way may be exactly the ones where a
   bad assumption did most damage, and they are under-represented in transcripts.
5. **Trace truncation.** Middle-out truncation can drop the moment an assumption
   was formed. High unknowable rates are the symptom. Raise `max_trace_chars` and
   re-run a sample to test sensitivity.

   An earlier version truncated head-only, which was worse: it deleted the tail of
   tool results, which is where the evidence for an inference usually sits, and
   made well-supported inferences look like blind guesses. Fixed to head+tail at
   4,000 chars. If you change the caps, re-read traces by hand before trusting any
   number that comes out.
6. **Model dependence.** Every number is conditioned on the extractor model. Re-run
   20 tasks on a different model before believing anything.
7. **Grader/oracle leakage in exp 2.** The oracle and grader are the same model
   family as the solver. A stronger solver may satisfy a rubric the grader reads
   generously. Spot-check 10 graded artifacts by hand.
8. **Self-ingestion.** The kit calls a model, and under `AAKIT_BACKEND=cli` those
   calls can land in the same transcript tree it reads. On the first run 2 real
   tasks became 5 that way. Session-id filtering does not fix it, because `claude
   -p` can inherit the parent session id and append to the transcript being
   measured. Handled now with a prompt sentinel, but check `aakit status` task
   counts against what you actually did.

---

## What to do with each outcome

**All three KILL.** The best possible result for your time. You have the number
nobody published, it says the market is correctly empty, and you saved yourself a
company. Write it up. A negative result with a pre-registration and CIs is
genuinely publishable content, and more credible than the positive version.

**Exp 1 survives, 2 and 3 kill.** Assumptions are costly but neither asking nor
retracting is the fix. Look at *detection and disclosure* instead: surface what was
assumed, let the human catch it. That is a much smaller product.

**Exp 1 and 3 survive, 2 kills.** The strongest case for the ledger, and the one
consistent with the literature. Don't ask more, just record and retract. This is
the version that folds cleanly into an existing commitment-and-dependency store.

**All three survive.** Do not celebrate. Re-run experiment 1 on a different
extractor model and get a second adjudicator on 20 items before you tell anyone. A
clean sweep on a single-operator sample with one model is more likely to be method
error than a discovery.
