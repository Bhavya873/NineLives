"""Stage G on MuJoCo: a seed and its saved file fly alike on any thread count, drawn cars,
recordings, eval reports, training and the obstacle settings. Skipped without the C++ build
(CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import argparse
import dataclasses
import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pytest
import yaml

from ninelives import eval as eval_module
from ninelives.eval import evaluate, write_report
from ninelives.eval import main as eval_main
from ninelives.run_storage import RunStorage
from ninelives.saved_scenarios import (
    SavedScenario,
    flown_hash,
    read_scenarios,
    write_scenarios,
)
from ninelives.saved_settings import differing_settings, saved_text, settings_hash, start_record
from ninelives.setup_loader import load_setup
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT, SimInputs, load_sim_config
from ninelives.train_config import load_train_config
from ninelives_sim import BatchedSim, MujocoEval, text_hash

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mujoco")

from ninelives.mujoco_batch import MujocoBatchedSim, MujocoCars  # noqa: E402

INPUTS = SimInputs.read()
VALIDATION_SEED = 20_000_000
TRAINING_SEEDS = range(10_000_000, 20_000_000)
BY_HAND = Path(__file__).parent / "data" / "scenario_by_hand.json"
SCENARIO_SETUP = CONFIGS_DIR / "train" / "scenarios.yaml"


def stage_g(inputs: SimInputs = INPUTS, **kwargs: object) -> str:
    return load_sim_config("realistic", "G", inputs=inputs, **kwargs)


def with_obstacles(old: str, new: str) -> SimInputs:
    """The repo's inputs with every `old` of obstacles.toml made `new`."""
    assert old in INPUTS.obstacles_toml
    text = INPUTS.obstacles_toml.replace(old, new)
    return dataclasses.replace(INPUTS, obstacles_toml=text)


def drawn(config: str, count: int, first_seed: int = VALIDATION_SEED) -> list[str]:
    """The scenario files of `count` seeds, without flying them."""
    return MujocoEval("off", config, count, first_seed, None).scenario_jsons()


def flight_steps(flights: MujocoEval, cars: int, config: str, threads: int) -> list[str]:
    """A fingerprint of every car's state after each physics step of the whole flight."""
    batch = MujocoCars(cars, config, threads)
    batch.place(flights)
    steps: list[str] = []

    def watch(_commands: np.ndarray, active: np.ndarray) -> None:
        state = np.where(np.asarray(active, bool)[:, None], batch.rows, 0.0)
        steps.append(hashlib.sha256(state.tobytes()).hexdigest())

    batch.fly(flights, watch=watch)
    return steps


def from_seeds(config: str, count: int, threads: int) -> tuple[list[str], str]:
    flights = MujocoEval("pd", config, count, VALIDATION_SEED, None)
    return flight_steps(flights, count, config, threads), flights.report()


def from_files(config: str, texts: list[str], threads: int) -> tuple[list[str], str]:
    named = [(f"file {index}", text) for index, text in enumerate(texts)]
    flights = MujocoEval.from_scenarios("pd", config, named)
    return flight_steps(flights, len(texts), config, threads), flights.report()


# One seed, one flight


def test_seeds_fly_alike_on_1_and_8_threads_and_from_their_files():
    config = stage_g()
    texts = drawn(config, 128)
    catalogue = {(s["obstacle"], s["variation"]) for s in map(json.loads, texts)}
    assert len(catalogue) == 20, "every variation with a chance must be among the seeds"

    one = from_seeds(config, 128, threads=1)
    eight = from_seeds(config, 128, threads=8)
    saved = from_files(config, texts, threads=8)

    assert len(one[0]) > 600
    assert eight == one
    assert saved == one


def test_a_saved_file_flies_as_before_after_a_generator_range_changes():
    config = stage_g()
    texts = drawn(config, 40)
    ramps = [text for text in texts if json.loads(text)["obstacle"] == "ramp"]
    changed = stage_g(with_obstacles("angle_deg = [6.0, 8.0]", "angle_deg = [9.0, 11.0]"))
    redrawn = drawn(changed, 40)
    assert [text for text in redrawn if json.loads(text)["obstacle"] == "ramp"] != ramps

    assert from_files(changed, ramps, 2) == from_files(config, ramps, 2)


def test_a_hand_written_scenario_flies_to_its_finish():
    saved = SavedScenario.of(BY_HAND.name, BY_HAND.read_text())

    report = evaluate("pd", "G", "realistic", 1, 0, simulator="mujoco", scenarios=[saved])

    (row,) = report["episodes"]
    assert (row["obstacle"], row["variation"], row["seed"]) == ("ramp", "by_hand", 20_000_000)
    assert row["success"], row
    assert report["obstacles_hash"] == "written by hand"


@pytest.mark.parametrize(
    ("change", "named"),
    [
        (lambda s: s.update(version=2), "version"),
        (lambda s: s.update(seed=30_000_000), "seed"),
        (lambda s: s.update(wheels=4), "wheels"),
        (lambda s: s["start"].pop("air_kg"), "air_kg"),
        (lambda s: s["driver"].update(speed_m_s=-1), "driver.speed_m_s"),
        (lambda s: s["course"]["pieces"][0].update(angle_deg=80), "course: piece"),
    ],
)
def test_a_bad_field_is_refused_with_the_file_and_the_field(change, named):
    scenario = json.loads(BY_HAND.read_text())
    change(scenario)

    with pytest.raises(ValueError, match=rf"mine\.json: scenario\.json: .*{named}"):
        SavedScenario.of("mine.json", json.dumps(scenario))


def test_saved_files_of_mixed_settings_report_one_hash_of_them_all():
    def report_of(*settings_hashes: str) -> str:
        saved = []
        for index, settings in enumerate(settings_hashes):
            scenario = json.loads(BY_HAND.read_text())
            scenario.update(seed=VALIDATION_SEED + index, settings_hash=settings)
            saved.append(SavedScenario.of(f"{index}.json", json.dumps(scenario)))
        return flown_hash(saved)

    assert report_of("aa", "aa") == "aa"
    assert report_of("aa", "bb") == report_of("bb", "aa") == text_hash(["aa", "bb"])
    assert report_of("aa", "bb") != report_of("aa", "cc")


def test_files_of_two_cars_or_one_seed_twice_are_refused(tmp_path):
    scenario = json.loads(BY_HAND.read_text())
    (tmp_path / "a.json").write_text(json.dumps(scenario))
    (tmp_path / "b.json").write_text(json.dumps({**scenario, "car": "reported"}))
    with pytest.raises(ValueError, match="mixes cars"):
        read_scenarios(tmp_path)

    (tmp_path / "b.json").write_text(json.dumps(scenario))
    with pytest.raises(ValueError, match="in two scenarios"):
        evaluate(
            "pd", "G", "realistic", 1, 0, simulator="mujoco", scenarios=read_scenarios(tmp_path)
        )


def test_an_empty_folder_and_an_existing_file_are_refused(tmp_path):
    with pytest.raises(ValueError, match="holds no scenario files"):
        read_scenarios(tmp_path)

    write_scenarios(tmp_path, [BY_HAND.read_text()])
    with pytest.raises(ValueError, match="exists"):
        write_scenarios(tmp_path, [BY_HAND.read_text()])
    with pytest.raises(ValueError, match="cannot save"):
        write_scenarios(BY_HAND, [BY_HAND.read_text()])
    with pytest.raises(ValueError, match="cannot read"):
        read_scenarios(tmp_path / "missing.json")


# Take-offs


def only_condition(wanted: str) -> SimInputs:
    """The catalogue with `wanted` in every scenario and no other condition in any."""
    text = INPUTS.obstacles_toml
    conditions = ("off_centre", "spinning", "low_air", "wind", "shoves", "stuck_nozzle")
    for condition in conditions:
        chance = "1.0" if condition == wanted else "0.0"
        text, count = re.subn(
            rf"(\[conditions\.{condition}\].*?chance = )[\d.]+", rf"\g<1>{chance}", text, flags=re.S
        )
        assert count == 1
    return dataclasses.replace(INPUTS, obstacles_toml=text)


def test_an_off_centre_car_is_still_off_the_line_at_the_first_piece():
    count = 200
    config = stage_g(only_condition("off_centre"))
    flights = MujocoEval("pd", config, count, VALIDATION_SEED, None)
    scenarios = [json.loads(text) for text in flights.scenario_jsons()]
    # The first piece starts at the line's second point, and the run-up lies along +X.
    first_piece_x_m = np.array([s["driver"]["line_m"][1][0] for s in scenarios])
    offset_m = np.full(count, np.nan)
    batch = MujocoCars(count, config, 8)
    batch.place(flights)

    def watch(_commands: np.ndarray, active: np.ndarray) -> None:
        x_m, z_m = batch.rows[:, 0], batch.rows[:, 2]
        arrived = np.asarray(active, bool) & np.isnan(offset_m) & (x_m >= first_piece_x_m)
        offset_m[arrived] = z_m[arrived]

    batch.fly(flights, watch=watch)

    arrived = np.abs(offset_m[~np.isnan(offset_m)])
    assert arrived.size > 0.9 * count
    # The smallest offset a start may have is 0.5 m.
    assert np.median(arrived) > 0.5, np.median(arrived)


# Seeds


@pytest.mark.parametrize(("seed", "why"), [(30_000_000, "exam"), (0, "older test seed")])
def test_an_eval_refuses_seeds_outside_the_two_blocks(seed, why):
    with pytest.raises(ValueError, match=why):
        evaluate("pd", "G", "realistic", 1, seed, simulator="mujoco")


def test_every_generated_scenario_the_trainer_flies_has_a_training_seed():
    sim = MujocoBatchedSim(64, stage_g(), 7, 8)
    sim.set_stage_mix([("G", 0.8, 0), ("A", 0.2, 0)])
    sim.reset()
    ended: dict[str, list[int]] = {"G": [], "A": []}

    for _ in range(1500):
        info = sim.step(np.zeros((64, sim.action_size()), np.float32))[4]
        for text in filter(None, info["episode"]):
            row = json.loads(text)
            ended[row["stage"]].append(row["seed"])

    assert len(ended["G"]) > 64, "envs must have reset onto new scenarios"
    assert all(seed in TRAINING_SEEDS for seed in ended["G"])
    assert len(set(ended["G"])) == len(ended["G"])
    # Other stages keep the whole 64-bit seed.
    assert any(seed not in TRAINING_SEEDS for seed in ended["A"])


def test_rapier_refuses_stage_g():
    with pytest.raises(ValueError, match="only on MuJoCo"):
        BatchedSim(2, stage_g(), 0, 1)
    with pytest.raises(ValueError, match="MuJoCo"):
        evaluate("pd", "G", "realistic", 1, VALIDATION_SEED)


# Drawn cars


def test_a_drawn_reported_car_flies_from_its_seed_and_its_file_with_its_own_tank(tmp_path):
    def run(car: str, folder: Path) -> dict:
        return evaluate(
            "pd",
            "G",
            "realistic",
            12,
            VALIDATION_SEED,
            randomize=True,
            simulator="mujoco",
            car=car,
            save_scenarios=folder,
        )

    current = run("current", tmp_path / "current")
    reported = run("reported", tmp_path / "reported")

    tanks = {
        car: [
            json.loads((tmp_path / car / f"seed_{seed}.json").read_text())["car_values"]
            for seed in range(VALIDATION_SEED, VALIDATION_SEED + 12)
        ]
        for car in ("current", "reported")
    }
    for ours, theirs in zip(tanks["current"], tanks["reported"], strict=True):
        assert theirs["tank_capacity_kg"] == pytest.approx(ours["tank_capacity_kg"] * 250 / 260)
    again = evaluate(
        "pd",
        "G",
        "realistic",
        1,
        0,
        simulator="mujoco",
        car="reported",
        scenarios=read_scenarios(tmp_path / "reported"),
    )
    assert again["episodes"] == reported["episodes"]
    assert again["episodes"] != current["episodes"]


# Reports


def test_a_report_counts_each_obstacle_and_variation_and_hashes_the_settings(tmp_path):
    inputs = with_obstacles("difficulty = 1.0", "difficulty = 0.5")

    report = evaluate(
        "pd", "G", "realistic", 40, VALIDATION_SEED, simulator="mujoco", inputs=inputs
    )

    assert report["obstacles_hash"] == text_hash([inputs.obstacles_toml])
    counts = [c for variations in report["obstacles"].values() for c in variations.values()]
    assert sum(c["episodes"] for c in counts) == 40
    assert sum(c["successes"] for c in counts) == sum(r["success"] for r in report["episodes"])
    for row in report["episodes"]:
        assert row["variation"] in report["obstacles"][row["obstacle"]]
    header = write_report(report, tmp_path).with_suffix(".csv").read_text().splitlines()[0]
    assert {"obstacle", "variation"} <= set(header.split(","))


def test_other_stages_report_no_obstacles():
    report = evaluate("pd", "A", "realistic", 2, 0, simulator="mujoco")

    assert "obstacles" not in report and "obstacles_hash" not in report
    assert "obstacle" not in report["episodes"][0]


def test_the_command_line_saves_scenarios_and_flies_them_again(tmp_path):
    run = ["--controller", "pd", "--simulator", "mujoco"]
    saved = tmp_path / "saved"
    eval_main(
        [*run, "--stage", "G", "--episodes", "3", "--save-scenarios", str(saved)]
        + ["--out", str(tmp_path / "seeds")]
    )
    eval_main([*run, "--scenarios", str(saved), "--out", str(tmp_path / "files")])

    seeds = json.loads((tmp_path / "seeds" / "eval_pd_G_realistic.json").read_text())
    files = json.loads((tmp_path / "files" / "eval_pd_G_realistic_scenarios.json").read_text())
    assert files["episodes"] == seeds["episodes"]
    assert files["obstacles_hash"] == seeds["obstacles_hash"]
    assert seeds["first_seed"] == VALIDATION_SEED


def test_recordings_of_saved_scenarios_have_their_own_default_folder(tmp_path, monkeypatch):
    storage = RunStorage(tmp_path, limit_bytes=1)
    monkeypatch.setattr(eval_module, "load_storage", lambda: storage)
    args = argparse.Namespace(
        record="all",
        record_dir=None,
        baseline=None,
        controller="pd",
        stage="G",
        mode="realistic",
        dr=False,
        car="current",
        air="constant",
        boost=False,
        outside_forces=None,
        no_wind=False,
        no_shoves=False,
    )

    folder = eval_module.record_request(args, saved_scenarios=True).directory

    assert folder == storage.recordings / "pd_G_realistic_scenarios"


@pytest.mark.parametrize(
    "option",
    [
        ["--seed", "20000000"],
        ["--episodes", "1"],
        ["--dr"],
        ["--stage", "A"],
        ["--mode", "arcade"],
        ["--car", "reported"],
    ],
)
def test_the_command_line_refuses_what_a_scenario_file_decides(option, capsys):
    arguments = ["--controller", "pd", "--simulator", "mujoco", "--scenarios", str(BY_HAND)]

    with pytest.raises(SystemExit):
        eval_main([*arguments, *option])

    assert option[0] in capsys.readouterr().err


def test_a_saved_scenario_flies_with_every_obstacle_switched_off():
    scenarios = read_scenarios(BY_HAND)
    inputs = with_obstacles("enabled = true", "enabled = false")

    report = evaluate(
        "pd",
        "G",
        "realistic",
        1,
        VALIDATION_SEED,
        simulator="mujoco",
        inputs=inputs,
        scenarios=scenarios,
    )

    assert [row["seed"] for row in report["episodes"]] == [scenarios[0].seed]


@pytest.mark.parametrize("air", ["constant", "pressure"])
def test_a_report_names_the_air_model_a_saved_file_was_flown_with(tmp_path, air):
    saved = tmp_path / "saved"
    seed = {"simulator": "mujoco", "car": "reported", "air": "pressure"}
    evaluate("pd", "G", "realistic", 1, VALIDATION_SEED, save_scenarios=saved, **seed)
    scenarios = read_scenarios(saved)

    report = evaluate(
        "pd",
        "G",
        "realistic",
        1,
        VALIDATION_SEED,
        simulator="mujoco",
        car="reported",
        air=air,
        scenarios=scenarios,
    )

    # The file does not state the air model: the run's is flown and reported.
    assert report.get("air", "constant") == air
    assert "air" not in json.loads(scenarios[0].text)


def test_a_stuck_nozzle_change_is_refused_on_stage_g():
    config = stage_g(change={"stuck_nozzle": "L_FL"})

    with pytest.raises(ValueError, match="obstacles.conditions.stuck_nozzle"):
        MujocoEval("pd", config, 1, VALIDATION_SEED, None)


# Recording


@pytest.mark.parametrize("randomize", [False, True])
def test_a_recorded_scenario_with_wind_and_shoves_flies_again(tmp_path, randomize):
    pytest.importorskip("mcap_protobuf")
    from ninelives.recording import RecordRequest
    from ninelives.replay_recording import read_run, replay

    text = INPUTS.obstacles_toml
    for condition in ("wind", "shoves"):
        text, count = re.subn(
            rf"(\[conditions\.{condition}\].*?chance = )[\d.]+", r"\g<1>1.0", text, flags=re.S
        )
        assert count == 1
    inputs = dataclasses.replace(INPUTS, obstacles_toml=text)
    seeds = range(VALIDATION_SEED, VALIDATION_SEED + 4)

    report = evaluate(
        "pd",
        "G",
        "realistic",
        len(seeds),
        seeds.start,
        simulator="mujoco",
        inputs=inputs,
        randomize=randomize,
        record=RecordRequest("all", tmp_path),
    )

    # A saved scenario states its car, so its file flies without randomize.
    config = stage_g(inputs)
    shoved = 0
    for scenario in drawn(stage_g(inputs, randomize=randomize), len(seeds)):
        still = {**json.loads(scenario), "shoves": []}
        assert json.loads(scenario)["wind"]["mean_speed_m_s"] > 0
        calm = from_files(config, [json.dumps(still)], 1)[0]
        shoved += from_files(config, [scenario], 1)[0] != calm
    # A run can end before its first shove is due.
    assert shoved > 0, "no run's shoves landed"
    for seed in seeds:
        path = tmp_path / f"seed_{seed}.mcap"
        metadata = read_run(path).metadata
        assert metadata["obstacles_hash"] == report["obstacles_hash"] == text_hash([text])
        assert json.loads(metadata["scenario"])["seed"] == seed
        # Flown from the file, so today's obstacle settings, which differ, play no part.
        assert replay(path) is None


def test_a_baseline_of_other_obstacle_settings_is_refused(tmp_path):
    from ninelives.recording import RecordRequest

    def run(inputs: SimInputs, **kwargs: object) -> dict:
        return evaluate(
            "pd", "G", "realistic", 2, VALIDATION_SEED, simulator="mujoco", inputs=inputs, **kwargs
        )

    baseline = write_report(run(INPUTS), tmp_path / "baseline")
    changed = with_obstacles("difficulty = 1.0", "difficulty = 0.5")

    with pytest.raises(ValueError, match="obstacles_hash"):
        run(changed, record=RecordRequest("changed", tmp_path / "runs", baseline))


# Training


def scenario_train_config(tmp_path: Path, **checkpoint: object) -> Path:
    config = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    config.update({"total_steps": 4096, "stages": ["G"], "simulator": "mujoco"})
    config["ppo"].update({"n_envs": 8, "n_steps": 128, "batch_size": 256, "n_epochs": 2})
    config["curriculum"]["stage_weights"] = {"G": 1.0}
    config["checkpoint"].update(
        {"every_steps": 2048, "eval_episodes": 4, "eval_seed": VALIDATION_SEED} | checkpoint
    )
    path = tmp_path / "scenarios.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def test_a_short_training_run_on_scenarios_writes_a_checkpoint(tmp_path):
    pytest.importorskip("stable_baselines3")
    from ninelives.train import train

    config = scenario_train_config(tmp_path)

    state = train(["--config", str(config), "--run-id", "run", "--runs-dir", str(tmp_path)])

    assert state.steps >= 4096
    assert (tmp_path / "run" / "best" / "model.zip").is_file()


def test_more_total_steps_are_checked_against_the_validation_seeds(tmp_path):
    pytest.importorskip("stable_baselines3")
    from ninelives.train import train

    # Room for the config's own two checkpoints, not for those of a far longer run.
    config = scenario_train_config(tmp_path, eval_seed=29_999_900)
    load_train_config(config)

    with pytest.raises(ValueError, match="checkpoint.eval_seed must be"):
        train(
            [
                "--config",
                str(config),
                "--run-id",
                "run",
                "--total-steps",
                "1000000",
                "--runs-dir",
                str(tmp_path),
            ]
        )


@pytest.mark.parametrize("eval_seed", [1_000_000, 19_999_999, 29_999_990])
def test_training_on_scenarios_scores_only_on_validation_seeds(tmp_path, eval_seed):
    with pytest.raises(ValueError, match="checkpoint.eval_seed must be"):
        load_train_config(scenario_train_config(tmp_path, eval_seed=eval_seed))


def test_training_on_scenarios_needs_mujoco(tmp_path):
    path = scenario_train_config(tmp_path)
    path.write_text(path.read_text().replace("simulator: mujoco", "simulator: rapier"))

    with pytest.raises(ValueError, match="needs simulator"):
        load_train_config(path)


# The setup's obstacles part


def test_a_setup_switches_obstacles_and_conditions_by_name():
    plain = load_setup(SCENARIO_SETUP).config
    changed = load_setup(
        SCENARIO_SETUP,
        [
            "obstacles.ramp.enabled=false",
            "obstacles.kicker.variations.pair.chance=2",
            "obstacles.conditions.wind.enabled=false",
        ],
    ).config

    scenarios = [json.loads(text) for text in drawn(stage_g(changed.inputs), 100)]

    assert plain.stages == ["G"] and plain.simulator == "mujoco"
    assert all(s["obstacle"] != "ramp" and "wind" not in s["conditions"] for s in scenarios)
    assert changed.inputs.obstacles_toml != plain.inputs.obstacles_toml
    assert settings_hash(changed) != settings_hash(plain)


@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        ("obstacles.rmap.enabled=false", "did you mean obstacles.ramp.enabled"),
        ("obstacles.ramp.variations.turnd.chance=1", "did you mean .*turned.chance"),
        ("obstacles.conditions.wnd.chance=1", "did you mean obstacles.conditions.wind.chance"),
        ("obstacles.ramp.top_speed_m_s=50", "cannot be set"),
        ("obstacles.generator.difficulty=2", "difficulty"),
        ("wind.outside_forces.strength=0.5", "obstacles.conditions.wind"),
    ],
)
def test_a_wrong_obstacle_setting_is_refused(assignment, message):
    with pytest.raises(ValueError, match=message):
        load_setup(SCENARIO_SETUP, [assignment])


def test_settings_without_a_catalogue_report_the_hash_of_the_one_they_fly():
    old = dataclasses.replace(INPUTS, obstacles_toml="")

    report = evaluate("pd", "G", "realistic", 2, VALIDATION_SEED, simulator="mujoco", inputs=old)

    assert report["obstacles_hash"] == text_hash([INPUTS.obstacles_toml])


def test_settings_saved_before_stage_g_still_load_and_keep_their_hash(tmp_path):
    config = load_setup(CONFIGS_DIR / "train" / "base.yaml").config
    old = dataclasses.replace(config, inputs=dataclasses.replace(config.inputs, obstacles_toml=""))
    raw = yaml.safe_load(saved_text(old, start_record(old)))
    del raw["texts"]["obstacles_toml"]
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))

    loaded = load_setup(path).config

    assert loaded.inputs.obstacles_toml == ""
    assert settings_hash(loaded) == settings_hash(old) != settings_hash(config)
    assert differing_settings(loaded, config) == []


# The documented examples

DOC = (REPO_ROOT / "docs" / "training-setup.md").read_text()


def catalogue_example(name: str) -> str:
    """The TOML block marked `<!-- obstacles: name -->` in docs/training-setup.md."""
    found = re.search(rf"<!-- obstacles: {name} -->\n```toml\n(.*?)```", DOC, re.S)
    assert found, f"docs/training-setup.md has no example {name!r}"
    return found[1]


@pytest.mark.parametrize(
    ("example", "obstacle", "variation"),
    [("add-variation", "ramp", "steep_two"), ("add-obstacle", "low_wall", "single")],
)
def test_the_documented_examples_add_to_the_catalogue(example, obstacle, variation):
    added = INPUTS.obstacles_toml + "\n" + catalogue_example(example)
    config = stage_g(dataclasses.replace(INPUTS, obstacles_toml=added))

    texts = drawn(config, 200)
    new = [
        text
        for text in texts
        if (json.loads(text)["obstacle"], json.loads(text)["variation"]) == (obstacle, variation)
    ]

    assert new
    assert len(from_files(config, new[:2], 2)[0]) > 0
