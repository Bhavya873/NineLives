"""Training setups: the parts table, what a setup and `--set` may say, the command that
shows them, the old files, and the examples in docs/training-setup.md."""

import dataclasses
import json
import re
import shutil
import tomllib

import pytest
import yaml

from ninelives import setup_loader, setup_parts, train, training_setup
from ninelives.eval import evaluate
from ninelives.setup_loader import effective_values, load_setup, preset_names
from ninelives.sim_config import (
    CARS,
    CONFIGS_DIR,
    REPO_ROOT,
    OutsideForces,
    SimInputs,
    load_sim_config,
)
from ninelives.toml_edit import set_toml_value, toml_leaves
from ninelives.train_config import (
    STAGE_NAMES,
    YAML_PATHS,
    TrainConfig,
    load_train_config,
    train_values,
)

TRAIN_DIR = CONFIGS_DIR / "train"
DOC = (REPO_ROOT / "docs" / "training-setup.md").read_text()
# The files that named every value before setups had parts.
FULL_FILES = sorted(
    path for path in TRAIN_DIR.glob("*.yaml") if "parts" not in yaml.safe_load(path.read_text())
)
PRESETS = [
    (part, preset)
    for part in setup_parts.PARTS
    for preset in preset_names(part)
    if preset != setup_parts.NO_CHANGE
]


def setup_file(tmp_path, content, name="setup.yaml"):
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else yaml.safe_dump(content))
    return path


def plain(tmp_path):
    return setup_file(tmp_path, {"parts": {}}, "plain.yaml")


def values_of(path, assignments=()):
    setup = load_setup(path, assignments)
    return {name: value for name, (_, value) in effective_values(setup).items()}


def differing_names(first, second):
    return [line.partition(":")[0] for line in training_setup.diff_lines(first, second)]


# The table


def every_value():
    """(source, path) of every setting there is: each TrainConfig field's YAML values and
    each value of the simulator's texts, for both cars."""
    train_paths = train_values(load_train_config(TRAIN_DIR / "base.yaml"))
    found = {("train", path) for path in train_paths}
    found |= {("train", f"curriculum.stage_weights.{stage}") for stage in STAGE_NAMES}
    for car in CARS:
        found |= set(setup_parts.source_values({}, SimInputs.read(car)))
    return found


def test_every_train_config_field_has_a_yaml_path():
    fields = {item.name for item in dataclasses.fields(TrainConfig)} - {"inputs"}
    values = train_values(load_train_config(TRAIN_DIR / "base.yaml"))
    for name in fields:
        path = YAML_PATHS[name]
        assert any(key == path or key.startswith(f"{path}.") for key in values), name


def test_every_sim_config_field_is_covered():
    text = load_sim_config(residual={"base": "pd"}, controller="hybrid", change={})
    assert set(json.loads(text)) == set(setup_parts.SIM_JSON_FIELDS)
    sources = {source for source, _ in every_value()}
    assert set(setup_parts.SIM_JSON_FIELDS.values()) <= sources


def test_every_value_belongs_to_exactly_one_part():
    wrong = {
        value: [rule.part for rule in setup_parts.rules_for(*value)]
        for value in every_value()
        if len(setup_parts.rules_for(*value)) != 1
    }
    assert not wrong


def test_a_value_in_two_parts_or_none_is_reported(monkeypatch):
    twice = setup_parts.Rule("wind", "train", "seed", setup_parts.LEARNING)
    monkeypatch.setattr(setup_parts, "RULES", [*setup_parts.RULES, twice])
    with pytest.raises(ValueError, match="belongs to 2 parts"):
        setup_parts.setting_of("train", "seed")
    with pytest.raises(ValueError, match="belongs to 0 parts"):
        setup_parts.setting_of("scenarios", "new_table.new_value")


@pytest.mark.parametrize(("part", "preset"), PRESETS)
def test_a_preset_holds_only_values_of_its_part_that_differ_from_base(tmp_path, part, preset):
    held = yaml.safe_load((setup_loader.PARTS_DIR / part / f"{preset}.yaml").read_text())
    base = values_of(plain(tmp_path))
    for key, value in setup_loader.flattened_keys(held):
        assert base.get(f"{part}.{key}") != value, f"{part}/{preset}: {key} repeats base"


@pytest.mark.parametrize(("part", "preset"), PRESETS)
def test_every_preset_loads(tmp_path, part, preset):
    load_setup(setup_file(tmp_path, {"parts": {part: preset}}))


@pytest.mark.parametrize(("preset", "strength"), [("half", 0.5), ("full", 1.0)])
def test_a_wind_preset_sets_the_strength_of_the_outside_forces(tmp_path, preset, strength):
    setup = load_setup(setup_file(tmp_path, {"parts": {"wind": preset}}))

    assert OutsideForces.of(setup.config.inputs.scenarios_toml) == OutsideForces(strength)


def test_a_setup_may_train_the_reported_car_on_random_cars(tmp_path):
    setup = load_setup(setup_file(tmp_path, {"parts": {"car": "reported"}}))

    assert setup.config.randomize
    assert setup.config.inputs.car == "reported"


def test_a_setup_may_train_stages_c_and_e_in_a_changed_wind(tmp_path):
    changes = {
        "stages.list": ["C", "E"],
        "wind.wind.storm.mean_speed_m_s": 9.0,
        "stages.stage_c.time_limit_s": 9.0,
    }
    path = setup_file(tmp_path, {"parts": {}, "set": changes}, "windy.yaml")

    setup = load_setup(path)

    assert setup.config.stages == ["C", "E"]
    scenarios = tomllib.loads(setup.config.inputs.scenarios_toml)
    assert scenarios["wind"]["storm"]["mean_speed_m_s"] == 9.0


def test_the_committed_example_is_a_setup_with_parts():
    setup = load_setup(TRAIN_DIR / "example.yaml")
    assert setup.has_parts
    assert setup.config.simulator == "mujoco"


def test_a_setup_without_presets_is_base_on_mujoco(tmp_path):
    base = load_train_config(TRAIN_DIR / "base.yaml")
    config = load_setup(plain(tmp_path)).config
    assert config.stages == base.stages
    assert config.simulator == "mujoco"
    assert config.ppo == base.ppo


# The old files


def toml_of(name):
    return (CONFIGS_DIR / name).read_text()


@pytest.mark.parametrize("path", FULL_FILES, ids=lambda path: path.stem)
def test_a_file_without_parts_reads_its_values_and_todays_texts(path):
    raw = yaml.safe_load(path.read_text())
    config = load_train_config(path)
    values = train_values(config)
    for name, value in setup_loader.flattened_keys(raw):
        if name.startswith("reward_overrides."):
            assert config.reward_overrides[name.partition(".")[2]] == float(value)
        elif name.startswith("play_moments.") or name.startswith("residual."):
            section, _, key = name.partition(".")
            assert values[section][key] == value
        else:
            assert values[name] == (float(value) if isinstance(values[name], float) else value)
    sent = json.loads(
        load_sim_config(
            config.mode,
            config.stages[0],
            reward_overrides=config.reward_overrides,
            inputs=config.inputs,
        )
    )
    assert sent["vehicle_toml"] == toml_of("vehicle.toml")
    assert sent["modes_toml"] == toml_of("modes.toml")
    assert sent["scenarios_toml"] == toml_of("scenarios.toml")
    assert sent["controllers_toml"] == toml_of("controllers.toml")
    assert sent["pieces_json"] == toml_of("pieces.json")
    reward = tomllib.loads(toml_of("reward.toml"))
    for name, value in config.reward_overrides.items():
        table, _, key = name.rpartition(".")
        reward[table or "weights"][key] = value
    assert tomllib.loads(sent["reward_toml"]) == reward


# One line each


@pytest.mark.parametrize(
    ("parts", "changed"),
    [
        ({"reward": "strict_heading"}, ["reward.shape.save_heading_scale_deg"]),
        ({"ppo": "refine"}, ["ppo.learning_rate"]),
        ({"random_car": "half"}, ["random_car.randomize_share"]),
        (
            {"stages": "flight"},
            ["stages.list", "stages.weights.A", "stages.weights.D", "stages.weights.F"],
        ),
        ({"controller": "legacy_allocation"}, ["controller.allocation.model"]),
    ],
)
def test_one_line_swaps_a_part_and_only_its_values_differ(tmp_path, parts, changed):
    swapped = setup_file(tmp_path, {"parts": parts})
    assert differing_names(load_setup(plain(tmp_path)), load_setup(swapped)) == changed


def test_a_changed_value_reaches_the_text_the_simulator_gets(tmp_path):
    path = setup_file(
        tmp_path,
        {"parts": {}, "set": {"car.thrusters.nozzles.L_FR.max_force_n": 9000}},
    )
    before = SimInputs.read().vehicle_toml
    after = load_setup(path).config.inputs.vehicle_toml
    changed = {
        key: value
        for key, value in toml_leaves(tomllib.loads(after)).items()
        if toml_leaves(tomllib.loads(before))[key] != value
    }
    assert changed == {"thrusters.nozzles.L_FR.max_force_n": 9000.0}


def test_a_table_header_in_a_comment_is_not_edited():
    text = "# see [wind.storm]\nspeed = 1.0\n[wind.storm] # the strong one\nspeed = 2.0  # m/s\n"
    edited = set_toml_value(text, "wind.storm.speed", 3.0)
    assert edited == text.replace("speed = 2.0", "speed = 3.0")


def test_booleans_text_and_lists_are_written_as_toml():
    text = '[a]\non = true\nname = "x"\npair = [\n  1.0, 2.0,\n]\n'
    edited = set_toml_value(text, "a.on", False)
    edited = set_toml_value(edited, "a.name", "y")
    edited = set_toml_value(edited, "a.pair", [3.0, 4.0])
    assert tomllib.loads(edited) == {"a": {"on": False, "name": "y", "pair": [3.0, 4.0]}}


def test_an_unchanged_value_leaves_the_text_as_it_was():
    text = "[a]\nrate = 1.50\n"
    assert set_toml_value(text, "a.rate", 1.5) == text


def test_a_value_that_is_not_there_is_refused():
    with pytest.raises(ValueError, match="not a value"):
        set_toml_value("[a]\nrate = 1.0\n", "a.speed", 2.0)


# Refusals


def refused(tmp_path, content, message, assignments=()):
    """`train` refuses the setup with `message` and makes no run folder."""
    runs = tmp_path / "runs"
    arguments = ["--config", str(setup_file(tmp_path, content)), "--run-id", "r"]
    for assignment in assignments:
        arguments += ["--set", assignment]
    with pytest.raises(ValueError, match=message):
        train.train([*arguments, "--runs-dir", str(runs)])
    assert not runs.exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ({"parts": {"rewrd": "current"}}, "unknown part 'rewrd'; did you mean reward"),
        ({"parts": {"ppo": "refin"}}, "unknown ppo preset 'refin'; did you mean refine"),
        ({"parts": {}, "stes": {}}, "unknown key 'stes'; did you mean set"),
        ({"parts": {}, "set": 3}, "set must be a mapping"),
        ({"parts": "ppo"}, "parts must be a mapping"),
        ({"parts": []}, "parts must be a mapping"),
        ({"parts": {}, "set": 0}, "set must be a mapping"),
        ({"parts": {}, "set": False}, "set must be a mapping"),
    ],
)
def test_a_wrong_part_preset_or_key_is_refused(tmp_path, content, message):
    refused(tmp_path, content, re.escape(message))


# (name, YAML value, what the refusal says)
WRONG_VALUES = [
    ("ppo.learnin_rate", "1.0", "unknown setting ppo.learnin_rate; did you mean ppo.learning_rate"),
    ("ppo.n_steps", "64.7", "ppo.n_steps must be a whole number"),
    ("ppo.n_epochs", "0", "ppo.n_epochs must be at least 1"),
    ("ppo.gamma", "1.5", "ppo.gamma must be from 0 to 1"),
    ("ppo.learning_rate", ".nan", "ppo.learning_rate must be a finite number"),
    ("ppo.net_arch", "[64, 0]", "ppo.net_arch must be"),
    ("random_car.randomize", "'false'", "random_car.randomize must be true or false"),
    ("stages.stage_a.height_m", "[1.0]", "stages.stage_a.height_m must be a list of 2"),
    ("stages.stage_a.height_m", "[3.0, 2.0]", "stage_a.height_m"),
    ("controller.pd.kp", "-1", "pd.kp"),
    ("reward.weights.tilt", "-1", "weights.tilt"),
    ("car.air_drag.air_density_kg_m3", "-1", "air_drag.air_density_kg_m3"),
    ("car.name", "reportd", "did you mean reported"),
    ("air.mode", "arcad", "arcade"),
    ("stages.list", "[A, F]", "set stages.weights.F"),
    ("controller.kind", "hybrid", "controller.kind must be ai"),
    ("car.chassis.dry_mass_kg", "1900.0", "URDF"),
    ("car.wheels.friction_slip", "2.0", "URDF"),
    ("obstacles.approach.max_roll_deg", "12.0", "compiled into the simulator"),
    ("obstacles.pieces_json", "x", "compiled into the simulator"),
    ("air.realistic.boost_ff", "0.5", "no driver presses Boost"),
    ("wind.outside_forces.strength", "1.5", "outside_forces.strength` must be from 0 to 1"),
    ("wind.outside_forces.shoves", "'no'", "wind.outside_forces.shoves must be true or false"),
    ("wind.wind.off.mean_speed_m_s", "1.0", "wind.wind.storm only"),
    ("wind.wind.breeze.mean_speed_m_s", "5.0", "wind.wind.storm only"),
]


@pytest.mark.parametrize(("name", "value", "message"), WRONG_VALUES)
def test_a_wrong_value_in_a_setup_is_refused(tmp_path, name, value, message):
    content = {"parts": {}, "set": {name: yaml.safe_load(value)}}
    refused(tmp_path, content, message)


@pytest.mark.parametrize(("name", "value", "message"), WRONG_VALUES)
def test_a_wrong_value_on_the_command_line_is_refused(tmp_path, name, value, message):
    refused(tmp_path, {"parts": {}}, message, [f"{name}={value}"])


@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        ("ppo.gama=0.9", "did you mean ppo.gamma"),
        ("ppo.gamma=1.5", "ppo.gamma must be from 0 to 1"),
        ("ppo.n_steps=2.5", "ppo.n_steps must be a whole number"),
        ("stages.stage_a.height_m=[1.0, 2.0]", "needs a setup with parts"),
        ("car.name=reported", "needs a setup with parts"),
        ("reward.weights.tilt=-1", "weights.tilt"),
    ],
)
def test_a_wrong_set_on_a_file_without_parts_is_refused(tmp_path, assignment, message):
    base = yaml.safe_load((TRAIN_DIR / "base.yaml").read_text())
    refused(tmp_path, base, message, [assignment])


def test_a_preset_with_another_parts_value_is_refused(tmp_path, monkeypatch):
    shutil.copytree(setup_loader.PARTS_DIR, tmp_path / "parts")
    (tmp_path / "parts" / "ppo" / "wrong.yaml").write_text("weights:\n  tilt: 1.0\n")
    monkeypatch.setattr(setup_loader, "PARTS_DIR", tmp_path / "parts")
    path = setup_file(tmp_path, {"parts": {"ppo": "wrong"}})
    with pytest.raises(ValueError, match="preset ppo/wrong: unknown setting ppo.weights.tilt"):
        load_setup(path)


@pytest.mark.parametrize(
    ("assignment", "name", "value"),
    [
        ("reward.weights.hard_landing=0", "reward.weights.hard_landing", 0.0),
        ("reward_overrides.shape.g_soft_limit=4", "reward.shape.g_soft_limit", 4.0),
        ("curriculum.window=10", "stages.curriculum.window", 10),
        ("normalize.clip_obs=5", "observation.clip_obs", 5.0),
        ("ppo.learning_rate=1e-4", "ppo.learning_rate", 1e-4),
    ],
)
def test_set_takes_both_names_on_both_kinds_of_file(tmp_path, assignment, name, value):
    for path in (TRAIN_DIR / "base.yaml", plain(tmp_path)):
        assert values_of(path, [assignment])[name] == value


# The command


def test_show_gives_value_source_and_kind_for_every_setting(tmp_path, capsys, monkeypatch):
    path = setup_file(tmp_path, {"parts": {"ppo": "refine"}, "set": {"reward.weights.tilt": 0.1}})
    monkeypatch.setattr(setup_loader, "FREEZE_PATH", tmp_path / "freeze.json")
    assert training_setup.main(["show", str(path), "--set", "run.seed=3"]) == 0
    note, header, *lines = capsys.readouterr().out.splitlines()
    assert note == "no freeze yet"
    assert header.split() == ["setting", "value", "source", "kind", "change"]
    rows = {line.split()[0]: line for line in lines}
    assert set(rows) == set(values_of(path, ["run.seed=3"]))
    assert all(re.search(r"\s(world|learning)\s+(free|fixed)$", line) for line in lines)
    assert rows["ppo.gamma"].endswith("free")
    assert rows["car.chassis.dry_mass_kg"].endswith("fixed")
    assert re.search(r"0\.0001\s+preset ppo/refine\s+learning", rows["ppo.learning_rate"])
    assert re.search(r"0\.1\s+setup\.yaml\s+learning", rows["reward.weights.tilt"])
    assert re.search(r"3\s+command line\s+learning", rows["run.seed"])
    assert re.search(r"base\.yaml\s+learning", rows["ppo.gamma"])
    assert re.search(r"vehicle\.toml\s+world", rows["car.air_drag.air_density_kg_m3"])


def test_a_freeze_locks_world_settings(tmp_path, capsys, monkeypatch):
    freeze = tmp_path / "freeze.json"
    freeze.write_text("{}")
    monkeypatch.setattr(setup_loader, "FREEZE_PATH", freeze)
    training_setup.main(["show", str(plain(tmp_path))])
    rows = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()[2:]}
    assert rows["air.mode"].endswith("locked")
    assert rows["ppo.gamma"].endswith("free")
    world = setup_file(tmp_path, {"parts": {"controller": "legacy_allocation"}})
    with pytest.raises(SystemExit, match="freeze.json locks.*controller.allocation.model"):
        training_setup.main(["check", str(world)])
    assert (
        training_setup.main(["check", str(setup_file(tmp_path, {"parts": {"ppo": "refine"}}))]) == 0
    )


@pytest.mark.parametrize(
    ("content", "assignments"),
    [
        ({"parts": {"car": "reported", "random_car": "none"}}, []),
        ({"parts": {"random_car": "none"}}, ["car.name=reported"]),
    ],
)
def test_a_freeze_locks_the_car(tmp_path, monkeypatch, content, assignments):
    freeze = tmp_path / "freeze.json"
    freeze.write_text("{}")
    monkeypatch.setattr(setup_loader, "FREEZE_PATH", freeze)
    refused(tmp_path, content, "freeze.json locks.*car.name", assignments)


def test_list_and_check(tmp_path, capsys):
    assert training_setup.main(["list"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert "ppo: current, refine" in listed
    assert len(listed) == len(setup_parts.PARTS)
    assert training_setup.main(["check", str(TRAIN_DIR / "example.yaml")]) == 0
    assert "ok, settings hash" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="unknown part"):
        training_setup.main(["check", str(setup_file(tmp_path, {"parts": {"x": "y"}}))])


# The documented examples


def doc_blocks(kind):
    """`{name: text}` of the blocks marked `<!-- kind: name -->` in the docs."""
    pattern = rf"<!-- {kind}: (\S+) -->\n```\w*\n(.*?)```"
    return dict(re.findall(pattern, DOC, re.DOTALL))


def test_the_docs_have_examples_of_each_kind_of_change():
    assert set(doc_blocks("setup")) == {"reward-weight", "random-ranges", "ppo", "new-preset"}
    assert set(doc_blocks("diff")) == set(doc_blocks("setup"))


@pytest.mark.parametrize("name", doc_blocks("setup"))
def test_a_documented_example_changes_what_it_says(tmp_path, capsys, monkeypatch, name):
    shutil.copytree(setup_loader.PARTS_DIR, tmp_path / "parts")
    for preset, text in doc_blocks("preset").items():
        (tmp_path / "parts" / f"{preset}.yaml").write_text(text)
    monkeypatch.setattr(setup_loader, "PARTS_DIR", tmp_path / "parts")
    path = setup_file(tmp_path, doc_blocks("setup")[name])
    assert training_setup.main(["diff", str(plain(tmp_path)), str(path)]) == 0
    assert capsys.readouterr().out == doc_blocks("diff")[name]


def test_set_can_drop_a_whole_optional_section_of_a_full_file():
    assert load_setup(TRAIN_DIR / "residual.yaml", ["residual=null"]).config.residual is None


def test_a_car_and_the_inputs_of_another_cannot_both_be_flown():
    with pytest.raises(ValueError, match="the inputs are of 'current'"):
        evaluate("pd", "A", "realistic", 1, 0, car="reported", inputs=SimInputs.read())
