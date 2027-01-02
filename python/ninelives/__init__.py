"""Nine Lives training tools (all physics comes from the Rust module `ninelives_sim`).

env.py             Gymnasium and SB3 adapters over the Rust BatchedSim
train.py           PPO training loop (python -m ninelives.train)
train_config.py    the training yaml config
curriculum.py      which stages and levels a run trains on
callbacks.py       progress, evaluation and checkpoint callbacks
rollout.py         runs a policy on fixed seeds
eval.py            fixed-seed evaluation report (python -m ninelives.eval)
saved_scenarios.py saved stage G scenario files and the counts per obstacle
clean_landing.py   whether a run that landed, landed well, by configs/clean_landing.toml
measure_clean_landings.py  the proposed settle limit, and PD's and the Hybrid's clean landings
                   (python -m ninelives.measure_clean_landings)
compare.py         paired comparison against the M7 bar
compare_policies.py  policies on the same seeds: runs fixed and broken, and whether the
                   gap is more than luck (python -m ninelives.compare_policies)
ideas.py           one record per idea, from prediction to decision (python -m ninelives.ideas)
idea_record.py     the record's file and what git says of it
idea_verdict.py    its checks, decision and recordings to watch
measure_speed.py   training steps per second and memory (python -m ninelives.measure_speed)
mirror.py          the left-right mirror of states, observations, nozzles, wind and cars
measure_mirror.py  flies mirrored pairs on MuJoCo (python -m ninelives.measure_mirror)
profile_round.py   where a training round's time goes (python -m ninelives.profile_round)
export.py          policy, viewer checkpoint and ONNX export
onnx_policy.py     the ONNX graph of a policy file
onnx_parity.py     ONNX against the Rust forward pass (python -m ninelives.onnx_parity)
whole_chain.py     training to replay as one run (python -m ninelives.whole_chain)
charts.py          README charts from results/
tune_pd.py         CMA-ES tuning of the PD gains
hover_experiment.py  the hover-hack reward experiment report
run_files.py       where a run keeps its files
run_tracking.py    optional MLflow tracking of a run (train --mlflow)
model_registry.py  registered policies and the champion, in the MLflow store
promote.py         makes a policy champion if it passes the rule (python -m ninelives.promote)
mlflow_store.py    where the MLflow store is, and the optional import of what uses it
keep_rule.py       the rule that decides whether a change stays
run_trial.py       runs one experiment and logs it (python -m ninelives.run_trial)
save_planner.py    which bad starts can be saved (python -m ninelives.save_planner)
save_search.py     the save planner's two searches
save_starts.py     the controllers on a sample of starts
save_study.py      how the save planner's search was chosen
save_flights.py    planned and controller flights for the save planner
scenario_count.py  stage G scenarios per difficulty band: rejected and the planner's labels
scenario_report.py those counts with PD's scores (python -m ninelives.scenario_report)
scenario_sheet.py  a contact sheet of the scenarios (python -m ninelives.scenario_sheet)
save_config.py     configs/save_planner.toml, checked
trial_log.py       the log of training experiments, one record per line
sim_config.py      builds the sim's JSON config from configs/
provenance.py      hashes that tie a result to its settings
"""

__version__ = "0.1.0"
