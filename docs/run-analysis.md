# Asking questions of recorded runs

A MuJoCo eval's results file and its MCAP recordings ([recording.md](recording.md)) become two
Parquet tables that DuckDB can search on this machine, with no cloud account. The SQL in
`sql/` is written to run in AWS Athena too, but **Athena has not been run**: nothing here
has been tried outside DuckDB.

## Commands

```bash
# record, then build the tables (build the Rust and C++ modules first, CONTRIBUTING.md)
python -m ninelives.eval --controller pd --stage A --simulator mujoco --record all --out <folder>
python -m ninelives.run_tables <folder>/eval_pd_A_realistic.json \
    --recordings <root>/recordings/pd_A_realistic

python -m ninelives.run_tables results/mujoco/eval_hybrid_A_realistic.json   # no recordings
python -m ninelives.run_space
python -m ninelives.measure_run_tables                                       # results/run_tables.json
```

Without `--out`, a MuJoCo eval overwrites the published files in `results/mujoco/`.

## Where things are

The storage root is set in `configs/run_storage.toml`. Left unset it is `runs/` in the main
checkout, which every git worktree shares, so runs are not lost with a worktree.

| Path under the root | What |
|---|---|
| `recordings/<folder>/seed_<n>.mcap` | What `eval --record` writes |
| `tables/runs/<batch>.parquet` | One row per run of the report, recorded or not |
| `tables/samples/<batch>.parquet` | One row per recorded step |
| `keep.json` | What the space command must never offer |

Training checkpoints are in the same root and are never listed or deleted.

A batch is one results file with its recordings. Its id is a hash of the report's content and
each recording's SHA-256, and a run is named by `batch_id` and `seed`. A batch that exists is
never written again, so building the same inputs twice is refused the second time. Built
under another root, they give the same rows. A build writes under temporary names and
publishes `runs` last.

The command refuses a Rapier report, a report that held Boost or has a run MuJoCo broke
(`simulator_fault`; the tables have no column for either), recordings outside the root, unfinished (`.partial`)
recordings, and a recording whose seed, settings, hashes, commit or result differ from the
report's. A batch built without recordings has no samples: its `samples` file is empty. The
tables hold neither a run's drawn values nor its course; they are in its recording
([recording.md](recording.md)).

A build killed partway can leave a `samples` file without its `runs` file, and building that
batch again is refused. The space command marks it `unfinished`; delete it with
`--delete tables/<batch>` and build again.

## The tables

The columns and their Glue types are listed in one place,
`python/ninelives/run_schema.py`. A test compares them with `infra/glue_tables.json`
(`{"runs": [{"Name", "Type"}], "samples": [...]}`) and is skipped while `infra/` does not
exist.

**`runs`** holds the report's settings and every column of a run's row under the report's own
names: `success`, `crash_cause`, `touchdown_fall_m_s` (the landing speed), and so on. Also:

- `body_touched` and `settle_after_landing_s` are the row's, null for a report made before
  rows had them. `clean_landing` says whether the run is a clean landing
  ([TECHNICAL.md](TECHNICAL.md) §8.3), and is null for a report that lacks either. The command
  prints the batch's landings and clean landings. The column keeps the limits of the day the
  table was built; `compare_policies` judges the measures again.
- `car` is `current` unless the report names another ([reported-car.md](reported-car.md)).
- `policy_hash` is null for PD and Off, so a join on it silently drops them.
- `physics_fingerprint` is the hash of the report's fingerprint and
  `physics_fingerprint_platform` the platform it was flown on; both are `no fingerprint` for a
  report made without one. Compare hashes of the same platform and `mujoco_version` only.
  `broken_or_fixed.sql` does not look at them.
- `generator_config_hash` is the report's `scenarios_hash`, the fingerprint of
  `scenarios.toml` as flown. For an older report without one it comes from the recording, so
  it is null for a run that has none.
- `randomize_mode` is false for an eval with `--keep-mode`, and `obstacles_hash` is stage G's.
  Both are null for a report that does not give them.
- `mcap_path` (from the root) and `mcap_sha256` come from the recording, so they are null for
  a run that has none.
- `touchdown_fall_m_s` is null, not 0, for a run that never landed.
- `landing_step`, `closing_speed_m_s` and the `situation_` columns come from the report's
  `run_facts`, so every run of the report has them; the measures below need its recording.
  All are null in a batch of a report made without `run_facts`.
- `before_landing_fix` is true for a result whose commit lacks the landing-speed fix
  (commit `e2939da6`, [DECISIONS.md](DECISIONS.md)): on driven stages its landing speeds are
  those of the start drop. It is null if the checkout cannot tell, as in a shallow clone or
  for a commit that no longer exists. A `-dirty` commit counts as its commit.

**`samples`** holds every recorded signal at the step it was recorded in, unchanged. As
[recording.md](recording.md) says, pose, velocities, thrust, valves, tank and wheel spin are
those at the **end** of a step, while contacts, sensors, wheel contact and suspension
describe its **start**. Nozzle and wheel values are arrays in the recording's order,
`contacts` is an array of structs (`part` is the `CarPart` number of the schema) and `events`
holds the step's events as JSON. The obstacles are not a signal over time and are left out.

## What each run is measured for

Every measure is worked out from the recording (`python/ninelives/run_measures.py`) and the
car's files. **Empty (null) means not measured**, never zero. If the car's files no longer
give the report's `physics_hash`, the measures that need them are left empty and the build
says so.

*Flight* is every step on which no wheel, body or roof touched. A body or roof point touches
within 5 mm, as in the crash rule. The *landing* is the episode's own: the first contact of
a car that starts in the air, or the first contact after a flight longer than
`upset_airborne_s` for a car that starts on its wheels.

| Column | Definition | Empty when |
|---|---|---|
| `heading_error_at_landing_deg` | Angle between the nose, flattened onto the ground, as the wheels last left the ground before the landing and on the landing step | No landing; no take-off from the wheels (every Stage A drop); the nose points straight up or down |
| `time_to_upright_s` | From the first step tilted past `upset_tilt_deg` (60°) to the next under `save_tilt_deg` (15°) | It never tipped over, or never got upright again |
| `air_left_kg` | Air left when the run ended (the report's column) | Unlimited air |
| `lowest_air_share_in_flight` | The least air in any flight step, as a share of the tank | Unlimited air; no flight |
| `share_at_limit` | By nozzle, the share of flight steps with the valve told to open at 0.999 or more | No flight; null inside the list for a nozzle the car does not have (`S_RL`, `S_RR` on the reported car) |
| `ai_pd_switches` | Steps on which the nozzles changed hands between the AI and PD | Any controller but the Hybrid |
| `hardest_contact_force_n` | The largest single contact force, tyres included | It never touched |
| `braking_spare_m` | The least, over the last flight before the landing and the landing itself, of height left to the landing's height (0 at or below it) less (v² − s²) / 2a, where v is the fall speed (0 rising), s the `crash_impact_speed_m_s` of 6 m/s and a full lift less gravity. Below 0, full lift could no longer slow the fall in time | No landing; a landing on step 1 |
| `closing_speed_m_s` | The fastest the body or roof closed on anything, by the crash rule's own reading: scrapes left out, and the speed from before the step | Only without `run_facts`; 0 for a car whose body never hit |
| `dead_nozzles` | Nozzles that gave no thrust with their valve over half open and the tank not empty | Empty list: none |

A crash ends the run on the step it is judged, so `hardest_contact_force_n` can miss the
force that would have followed; "hard hit" is judged on the closing speed instead. The
braking figure takes the lift as upright, without Boost or drag, and takes the height the
car did land at, so it is worked out after the fact.

## Likely causes of failure

`configs/failure_rules.toml` holds five rules, checked in this order. Each gives a signed
margin: above 0 the run kept the rule, 0 or below it broke it. A failed run lists **every**
rule it broke, and "unknown" if it broke none. A rule whose measure is empty has no margin
and matches nothing. **These are likely causes, not proof:** a rule says what was true of a
run, not that it made the run fail. For that reason the report also says how many
successful runs each rule matches.

| Rule | Margin |
|---|---|
| `wrong_heading` | 30° − `heading_error_at_landing_deg` |
| `out_of_air` | `lowest_air_share_in_flight` − 0.02, the share below which thrust fades |
| `thruster_at_limit` | 0.5 − the largest of `share_at_limit` |
| `late_braking` | `braking_spare_m` − 0 |
| `hard_hit` | 6 m/s − `closing_speed_m_s` |

The limit of `thruster_at_limit` is **our choice**; the other four are the simulator's own,
and a test holds them to its configs. It was chosen on seeds 0 to 999 of the reported car,
before any run on the report's seeds: of the values 0.25, 0.4, 0.5, 0.6 and 0.8 it is the
lowest at which under 1 in 5 successful runs match, averaged over PD and the Hybrid on
Stages A and F (36%, 23%, 18%, 12% and 5%; the failed runs' average is 25% at 0.5). It
separates failed from successful runs well on Stage F and not at all on Stage A: on the
report's seeds it matches 38% of PD's successful Stage A runs and 35% of the Hybrid's,
against 46% and 30% of their failed ones. Do not read it as a cause there.

Two rules match no successful run partly by definition: a hard hit is a crash, and on
Stage F a judged landing turned 30° or more fails the run.

```bash
python -m ninelives.failure_causes <root>/tables/runs/<batch>.parquet   # any recorded batch
python -m ninelives.measure_failure_causes                              # the first report
python -m ninelives.planted_faults                                      # the check below
```

`measure_failure_causes` writes `results/failure_causes.json`: PD and the shipped Hybrid
with the reported car, Stages A and F, seeds 28,400,000 to 28,400,999. **No policy was
trained on the reported car,** so the Hybrid's numbers are not what its AI can do. It also
compares each margin's sign with a verdict the margin code did not compute
(`margin_agreement`):

| Rule | Compared with |
|---|---|
| `wrong_heading` | The report's `landing_heading_error_deg` of 30° or more, which only a run with a save has |
| `out_of_air` | A flight step whose `thrust_gate` is below 1 |
| `thruster_at_limit` | The share counted again in SQL over `samples` |
| `late_braking` | `touchdown_fall_m_s` above 6 |
| `hard_hit` | `crash_cause` of `hard_impact` |

## Planted faults

`planted_faults` flies the same seeds with and without a fault and asks whether the
measures find it (`results/planted_faults.json`):

- **A lift nozzle stuck shut** for the whole run, Stages A and F: seeds 0 to 249 of the
  block on `L_FL`, then `L_FR`, `L_RL` and `L_RR`. Named if `dead_nozzles` is exactly that
  nozzle. A nozzle whose valve never opened cannot be seen and counts as missed.
- **The car turned 90°** 0.1 s before it lands, Stage F: left for an odd seed, right for an
  even one, with the same position, velocity and air. Named if `wrong_heading` matches.
  Putting the car back shuts its valves, zeroes the air it has used and sets its wheels to
  the speed along the nose.

The runs with a fault are recorded to a temporary folder only: they look like ordinary
recordings and cannot be flown again.

## Rare situations

Every MuJoCo eval counts eight in `summary.situations`, with the success rate of the runs
that met each, or "too few to say" under 100 runs (`crates/nl-py/src/situations.rs`). The
eval's `run_facts` says which each run met; null where one cannot apply to it.

| Name | A run meets it if | Null when |
|---|---|---|
| `nozzle_at_limit` | A valve was told to open fully on a flight step | |
| `low_air_in_flight` | The tank was under 10% on a flight step | Unlimited air |
| `two_wheels_first` | Exactly two wheels touched on the landing step | No landing |
| `tilt_past_150` | It was tilted past 150° at any step | |
| `stuck_lift_nozzle` | Its car had a lift nozzle stuck shut | |
| `ai_pd_switch_in_spin` | The AI and PD changed hands while it spun faster than `save_max_spin_rad_s` | Any controller but the Hybrid |
| `shove_before_landing` | An outside force shoved it within 0.5 s of the landing | No landing |
| `take_off_before_landing` | It left the ground from its wheels, then landed | |

## Comparing two policies

`ninelives.compare_policies` answers two questions about a change: which runs did it fix or
break, and is it really better, or only luck? It reads `runs` tables, so record the evals,
table them and then compare:

```bash
for c in pd hybrid; do
  python -m ninelives.eval --controller $c --stage A --simulator mujoco --car reported \
      --seed 28400000 --record all --record-dir <root>/recordings/<name>/${c}_A --out <folder>
  python -m ninelives.run_tables <folder>/eval_${c}_A_realistic_reported.json \
      --recordings <root>/recordings/<name>/${c}_A     # prints the runs table it wrote
done
python -m ninelives.compare_policies --baseline <pd runs.parquet> \
    --candidate hybrid <hybrid runs.parquet> --out <report.json>
```

Beside the success gap it gives every batch's landings and clean landings
([TECHNICAL.md](TECHNICAL.md) §8.3) and each candidate's gap in clean landings with its 95%
interval. That gap is "clearly lower" only if the interval is wholly below 0, reads "not
measured" if any batch lacks a measure, and does not change the verdict.

An **arm** is the baseline or one candidate: one `runs` table per training seed, or one alone
for a fixed controller such as PD. Repeat `--candidate <name> <tables>...` to judge several
candidates at once. Without `--out` the report is printed.

**Refused,** with the setting and both values named: other scoring seeds, or a seed that
drew another `preset`, `strength` or `spin_axis`; another stage, mode, widening, random-car
setting, `--keep-mode` (for random cars), car, car model, physics, MuJoCo version,
scenarios, stage G obstacles, physics fingerprint or fingerprint platform; a setting that is
unknown (two unknowns are not taken to be equal, so rerun an old eval); within one arm, two
controllers, two controller configs or the same policy twice; and seeds of 30,000,000 and
up, which are kept for the exam. Arms may differ in controller, controller config, policy
and commit. The function takes `allow_exam_seeds=True` for the exam command; the command
line cannot.

Saved stage G scenario files are told apart by seed and obstacle settings only, which the
files state themselves: **a hand edit to a file's obstacles is not detected.**

**The gap** is candidate minus baseline success rate, and the test follows the arms:

| Arms | Interval of the gap | p-value |
|---|---|---|
| One batch each | Paired (Wald), run by run | Exact McNemar |
| Several training seeds each | Welch t on the per-seed success rates | The same test |
| Several against one | One-sample t on the per-seed gaps to the one | The same test |

- The **verdict** is `better` or `worse` if the p-value, adjusted for the number of candidates
  by Holm's method, is under 0.05, and `unclear` otherwise. The 95% interval shown is not
  adjusted, so with several candidates it can leave out 0 while the verdict is `unclear`.
  With one batch each that can also happen with one candidate, because the interval and the
  p-value are worked out differently: 5 runs fixed and none broken of 50 give p = 0.0625
  (`unclear`) and an interval of +1.7 to +18.3 points.
- If every training seed of each arm passed equally many runs, there is no spread to judge by:
  `unclear`, with the reason and no interval. So is a pair of batches that passed exactly
  the same runs.
- `smallest_visible_gap` is the true gap that would be called better or worse about 4 times
  in 5: (t at 1 − 0.025 / candidates + t at 0.8) × standard error, normal for one batch each.
  It is approximate, and null without a spread.
- With one batch each, the result is about those two policies, **not** about the training
  recipe. With one batch on one side, that one controller or policy is taken as fixed.

**Fixed** runs are seeds every baseline batch failed and every candidate batch passed;
**broken** runs the reverse. Each lists the causes of the failing side (the rules above) and
both arms' recordings, as paths from the storage root, null where a run was not recorded.
A failed run without a recording is "not recorded": most rules cannot judge it.

`--group` keeps one group of seeds, such as hard cases: `preset=<name>`,
`spin_axis=<name>` or `"strength>=<x>"`. These are drawn before the flight, so they are the
same in both arms. Choosing runs by what happened in flight, or by who failed, would bias
the gap, so there is no such group.

Later tools can call `compare_policies(baseline, candidates, group)` and read the same data
the command writes.

## Queries

| File | Question |
|---|---|
| `sql/pass_rate.sql` | Pass rate of every batch by stage and policy, with its mode, car and draw settings |
| `sql/broken_or_fixed.sql` | The seeds one batch passes and another fails. Parameters: baseline batch id, then candidate |
| `sql/landing_speed_by_result.sql` | Landings, mean and highest landing speed by result, without undated or old results |

`broken_or_fixed.sql` calls a seed `not comparable` when stage, mode, draw settings, physics,
car, MuJoCo version or `scenarios.toml` differ. The last is `generator_config_hash`, which an
older report has only for its recorded runs. The query takes it from any run of the batch
that has one; **against an older batch with no recordings, a changed `scenarios.toml` cannot
be detected** and shows as broken or fixed runs.

```python
import duckdb
from pathlib import Path
from ninelives.run_storage import load_storage

tables = load_storage().tables
db = duckdb.connect()
for name in ("runs", "samples"):
    files = f"read_parquet('{tables / name}/*.parquet', union_by_name=true)"
    db.execute(f"CREATE VIEW {name} AS SELECT * FROM {files}")
print(db.execute(Path("sql/pass_rate.sql").read_text()).fetchall())
db.execute(Path("sql/broken_or_fixed.sql").read_text(), ["<baseline batch>", "<candidate batch>"])
```

`union_by_name=true` lets one view hold batches built before and after a column was added.
Batches built before the physics fingerprint give null there:

```sql
SELECT batch_id, coalesce(physics_fingerprint, 'no fingerprint') AS physics_fingerprint
FROM runs GROUP BY ALL;
```

Totals from these queries are tested against the results files they were built from, and
`samples` against the official MCAP reader.

## Space

`python -m ninelives.run_space` shows the space `recordings/` and `tables/` take against
`limit_gb`, and what could go. It deletes nothing by itself.

```bash
python -m ninelives.run_space --keep recordings/pd_A_realistic/seed_8.mcap
python -m ninelives.run_space --delete tables/<batch> recordings/<folder>
```

It counts and lists only `recordings/` and `tables/`, so record under `recordings/`.
A name is a recording, a folder of recordings or `tables/<batch>`. A kept run is never
offered, and it protects every batch whose `runs` table names its recording. A kept batch
protects the recordings it names. `ninelives.ideas finish` marks the recordings an idea's record
links ([ideas.md](ideas.md)). One refused name stops the whole `--delete`. Deleting a
recording leaves its batch's tables, whose `mcap_path` then points at nothing.

## Why every step in Parquet

Three layouts were compared on 1,000 recorded runs (PD, Stage A, seeds 0 to 999, of which
271 failed) with `python -m ninelives.measure_run_tables`, on an Apple M1 Pro
(`results/run_tables.json`). Times are medians of 5, each in a fresh process, with the files
just written, so the operating system's cache was warm.

| | MCAP read directly | Parquet, every step | Parquet, summaries + failed runs' steps |
|---|---|---|---|
| Size | 215.7 MB | 175.9 MB | 9.4 MB |
| Build time | none | 26.4 s | 22.8 s |
| Pass rate | 0.216 s | 0.018 s | 0.018 s |
| Peak speed over every step of every run | 2.69 s | 0.024 s | 0.017 s, from a summary |
| One run's height over time | 0.001 s | 0.051 s | 0.045 s, failed runs only |

**The tables keep every step.** The summaries are about a nineteenth of the size and as
fast, but answer a peak only for a signal chosen before the build, and show the steps of no
run that passed; anything else means reading the MCAP files and building again. Every step
costs 176 MB and 26 s per 1,000 runs, and answers the question about all steps about 110
times faster than the MCAP files do. For one run's signal, reading its own MCAP file is the
fastest by far.

The Parquet sizes come on top of the MCAP files, which stay: together about 392 MB per 1,000
runs, so the 20 GB limit holds about 50,000 recorded Stage A runs.

The machine was also running other work (load average 4 when the measurement began and 17
when it ended), so small differences between the two Parquet layouts mean little.
