# From idea to decision

Every idea tried gets one record, `docs/ideas/<name>.yaml`, so that good ideas are built on and
bad ones are not tried twice. Run `python -m ninelives.ideas list` before you start one.

A record has three parts: `plan` (the idea, predicted effect, pass rule and seeds), `note` (a
person's own words) and `result` (the decision and why). It is not a second source of scores:
its numbers are the ones `ninelives.compare_policies` gives for the batches it names
([run-analysis.md](run-analysis.md)). Training trials stay in `results/trials.jsonl` and MLflow.

## Five steps

These are the commands run for the first record,
[hybrid-over-pd-on-stage-f](ideas/hybrid-over-pd-on-stage-f.yaml). Set up the venv and build
both modules first ([CONTRIBUTING.md](../CONTRIBUTING.md#setting-up)), and export
`PYTHONPATH=build/cpp/python`. `ROOT` is the storage root, which
`python -m ninelives.run_space` prints first, and `OUT` an empty folder for the reports.

### 1. Start: say what you expect

```bash
python -m ninelives.ideas start hybrid-over-pd-on-stage-f \
  --idea "On Stage F, flying the shipped Hybrid instead of PD lands the reported car more often without giving up the landings PD already makes." \
  --predict "On seeds 28,400,000 to 28,400,999 the Hybrid gained 3.1 points but broke 26 of PD's 69 landings, so expect the gain to pass and the landings check to fail: dropped. The 10% limit on lost landings is our choice." \
  --stage F --car reported --seed 28500000 --episodes 1000 \
  --arm pd --arm hybrid \
  --check name=wins measure=gap arm=hybrid against=pd limit=0 \
  --check "name=keeps PD's landings" measure=broken arm=hybrid against=pd limit=10
```

### 2. Commit the record, before any scored run

```bash
git add docs/ideas/hybrid-over-pd-on-stage-f.yaml
git commit -m "Start the idea hybrid-over-pd-on-stage-f, before any scored run"
```

### 3. Fly and build the tables

```bash
for c in pd hybrid; do
  python -m ninelives.eval --controller $c --stage F --simulator mujoco --car reported \
      --seed 28500000 --record all --record-dir $ROOT/recordings/hybrid-over-pd-on-stage-f/$c \
      --out $OUT
done
for c in pd hybrid; do
  python -m ninelives.run_tables $OUT/eval_${c}_F_realistic_reported.json \
      --recordings $ROOT/recordings/hybrid-over-pd-on-stage-f/$c
done
```

The two evals and their tables took about 2.5 GB of the 20 GB limit.

### 4. Finish: let the rule decide

Give each arm the `runs` table that step 3 printed:

```bash
python -m ninelives.ideas finish hybrid-over-pd-on-stage-f \
  --runs pd $ROOT/tables/runs/27d0b3a136341887.parquet \
  --runs hybrid $ROOT/tables/runs/e6fb11a647051387.parquet
```

Commit the record again. Here the decision was **dropped**. The prediction was half right: the
landings check failed as expected, but the gain, predicted to pass, came out unclear.

### 5. Read, watch and note

```bash
python -m ninelives.ideas list
python -m ninelives.replay_recording $ROOT/recordings/hybrid-over-pd-on-stage-f/pd/seed_28500033.mcap
python -m ninelives.replay_recording $ROOT/recordings/hybrid-over-pd-on-stage-f/hybrid/seed_28500033.mcap
```

The record's `recordings` are paths from `ROOT`: here PD lands seed 28,500,033 and the Hybrid
does not. Open a pair in an MCAP viewer ([recording.md](recording.md)); `replay_recording`
checks that a file still flies the same. Write what you saw into `note:` by hand. `list` shows
it apart from the result, and no command writes it.

## The rule

`start` takes a list of checks. Each names a measure, the arm it judges, the arm it judges it
`against`, a `limit`, and optionally a scenario `group` (as `compare_policies --group`) and the
training `seeds` to take (`seeds=1,2`).

| Measure | `limit` | Passes | Fails | Unclear |
|---|---|---|---|---|
| `gap`: success of `arm` minus `against` | Points | The whole 95% interval is at or above it; for a limit of 0 or more, compare must also say `better` | The whole interval is below it | Anything else, also with no interval |
| `broken`: runs `against` landed and `arm` did not | Percent of the landings of `against` | Every training seed is at or under it | Any training seed is over it | `against` landed nothing |

`broken` compares one training seed at a time, and `against` may give one batch only.

- **Decision:** any check failed: `dropped`. All passed: `kept`. Otherwise `unclear`.
- **Every check must pass.** "Any of these 4 kinds wins" is therefore written as 4 ideas, one
  per kind.
- `gap` can be `unclear` with an interval just above 0, as in the first record: with one batch
  each, the interval and compare's verdict are worked out differently.

## Arms and training seeds

A fixed controller such as PD or the shipped Hybrid has no training seeds: `--arm pd`. A
training recipe lists them: `--arm heavier 1 2 3`. `finish` then takes its tables in the same
order, `--runs heavier <seed 1> <seed 2> <seed 3>`. If a batch's policy is registered in MLflow,
the record links the run, and `finish` refuses a run trained with another seed. Without an MLflow
run the link is null and the seed is taken on trust. `--mlflow <folder>` names another store than
`mlruns/`.

## What `finish` refuses

- A record that was never committed, or already has a result.
- A `plan` that differs from the one in the first commit that added the file. To change the rule
  or the seeds, start an idea with a new name.
- Exam seeds (30,000,000 and up).
- A batch flown at a commit that does not contain that first commit.
- Other stage, mode, car, random-car setting or seeds than planned (stage G leaves out exactly
  the impossible scenarios), a wrong number of tables, or batches that `compare_policies` cannot
  compare.
- Changed runs of which none was recorded on both sides.

Do not rebase or squash away the start commit before `finish`: the batches would no longer
contain it. A commit ending `-dirty` in the record had uncommitted code or configs.

`finish` cannot tell which arm a table was meant for. Check `controller` under `arms` in the
result.

## Recordings

`finish` picks up to 5 changed runs (2 fixed, 2 broken and 1 that no failure rule explains, with
gaps filled from the others), links one recording per side and marks each to keep, so
`ninelives.run_space` never offers it. The rest of the runs can be deleted there. Recordings stay
on the machine that flew them; git holds only the record. With fewer than 3 recordings the record
says why.
