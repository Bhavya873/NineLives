"""The report of the generated scenarios with PD's scores (`ninelives.scenario_report`).
Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import dataclasses
import json
from pathlib import Path

import pytest

from ninelives.save_config import load_planner_config
from ninelives.sim_config import REPO_ROOT, SimInputs, load_sim_config
from ninelives.toml_edit import set_toml_value
from ninelives_sim import MujocoEval

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mujoco")

from ninelives import scenario_report  # noqa: E402
from ninelives.save_planner import write  # noqa: E402
from ninelives.scenario_count import count_scenarios  # noqa: E402

INPUTS = SimInputs.read("reported")
FIRST_PD_SEED = scenario_report.PD_SEEDS.start


@pytest.fixture(scope="module")
def counts() -> dict:
    """A complete count of one scenario per band, with a short search."""
    planner = load_planner_config()
    search = dataclasses.replace(planner.search, tries_per_start=99)
    policy = (REPO_ROOT / "models" / "policy.json").read_text()
    return count_scenarios(
        dataclasses.replace(planner, search=search), INPUTS, "realistic", policy, 2, 20_600_000, 1
    )


def count_file(folder: Path, counts: dict) -> Path:
    path = folder / "counts.json"
    write(path, counts)
    return path


def test_the_report_scores_pd_on_every_band_and_every_variation_that_is_off(tmp_path, counts):
    saved: list[tuple[int, int]] = []

    report = scenario_report.scenario_report(
        INPUTS,
        "realistic",
        count_file(tmp_path, counts),
        FIRST_PD_SEED,
        30,
        save=lambda so_far: saved.append((len(so_far["bands"]), len(so_far["variations_off"]))),
    )

    assert saved == [(1, 0), (2, 0), (3, 0), (4, 0), (4, 1)]
    assert [band["difficulty"] for band in report["bands"]] == [0.25, 0.5, 0.75, 1.0]
    for band in report["bands"]:
        assert sum(band["shares"].values()) == pytest.approx(1.0)
        assert sum(band["unknown_parts"].values()) == band["counts"]["unknown"]
        pd = band["pd"]
        assert pd["episodes"] == 30 - len(pd["rejected_seeds"])
        assert pd["success_rate"] == pd["successes"] / pd["episodes"]
        assert pd["ci95"][0] <= pd["success_rate"] <= pd["ci95"][1]
        variations = [v for o in pd["obstacles"].values() for v in o["variations"].values()]
        for key in ("episodes", "successes"):
            assert sum(o[key] for o in pd["obstacles"].values()) == pd[key]
            assert sum(v[key] for v in variations) == pd[key]
    (off,) = report["variations_off"]
    assert (off["obstacle"], off["variation"], off["why"]) == (
        "flip_plate",
        "flat_spin",
        "chance = 0",
    )
    unmeasured = {"solids": False, "measurement": "no solids, not measured"}
    assert off["hits"] == {"current": unmeasured, "reported": unmeasured}
    assert off["pd_alone"]["episodes"] == 30
    assert report["car"] == "reported"
    assert report["names"]["halfpipe"]["name"] == "Half-pipe"
    assert report["names"]["slippery_patch"] == {
        "name": "Slippery patch",
        "variations": {"one": "One", "several": "Several", "before_ramp": "Just before a ramp"},
    }
    assert report["names"]["split_grip_road"] == {
        "name": "Split-grip road",
        "variations": {
            "one_side": "One side",
            "sides_swap": "Sides swap",
            "slippery_middle": "Slippery middle",
        },
    }


def test_a_variation_switched_off_is_listed_with_its_top_speed():
    text = set_toml_value(INPUTS.obstacles_toml, "ramp.variations.turned.enabled", False)

    off = list(scenario_report.variations_off(text))

    assert off == [
        ("ramp", "turned", "enabled = false"),
        ("flip_plate", "flat_spin", "chance = 0"),
    ]
    hits = scenario_report.read_hits()["reported"]
    assert scenario_report.hit_result(hits, "ramp", "turned") == {
        "solids": True,
        "top_speed_m_s": 18,
    }
    with pytest.raises(ValueError, match="ramp/steep is not in the reported car's hits"):
        scenario_report.hit_result(hits, "ramp", "steep")


def test_every_variation_of_an_obstacle_that_is_off_is_listed():
    text = set_toml_value(INPUTS.obstacles_toml, "kicker.enabled", False)

    off = [row for row in scenario_report.variations_off(text) if row[0] == "kicker"]

    assert [variation for _, variation, _ in off] == ["one_side", "zigzag", "pair"]


def test_only_the_asked_variation_is_drawn():
    alone = scenario_report.only_variation(INPUTS, "flip_plate", "flat_spin")
    config = load_sim_config("realistic", "G", inputs=alone)

    texts = MujocoEval("off", config, 20, FIRST_PD_SEED, None).scenario_jsons()

    drawn = {(s["obstacle"], s["variation"]) for s in map(json.loads, texts)}
    assert drawn == {("flip_plate", "flat_spin")}


def test_pd_flights_do_not_depend_on_the_block_size(monkeypatch):
    whole = scenario_report.fly_pd(INPUTS, "realistic", FIRST_PD_SEED, 20)
    monkeypatch.setattr(scenario_report, "BLOCK", 7)

    assert scenario_report.fly_pd(INPUTS, "realistic", FIRST_PD_SEED, 20) == whole
    assert [row["seed"] for row in whole[0]] == list(range(FIRST_PD_SEED, FIRST_PD_SEED + 20))


@pytest.mark.parametrize(
    ("first_seed", "count"),
    [(FIRST_PD_SEED - 1, 1), (FIRST_PD_SEED, 10_001), (30_000_000, 1), (FIRST_PD_SEED, 0)],
)
def test_pd_seeds_outside_the_block_are_refused(tmp_path, counts, first_seed, count):
    with pytest.raises(ValueError, match="20610000 to 20619999 only"):
        scenario_report.scenario_report(
            INPUTS, "realistic", count_file(tmp_path, counts), first_seed, count
        )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c.update(car="current"), "another car"),
        (lambda c: c.update(mode="arcade"), "another mode"),
        (lambda c: c.update(physics_hash="0"), "another physics_hash"),
        (lambda c: c.update(car_model_hash="0"), "another car_model_hash"),
        (lambda c: c["bands"][2].update(obstacles_hash="0"), "obstacles_hash"),
        (lambda c: c["bands"].pop(), "difficulty bands"),
    ],
)
def test_a_count_of_something_else_is_refused(tmp_path, counts, change, message):
    changed = json.loads(json.dumps(counts))
    change(changed)
    path = count_file(tmp_path, changed)

    with pytest.raises(ValueError, match=message):
        scenario_report.read_counts(path, INPUTS, "realistic")


def test_the_command_writes_the_report_and_clears_its_partial(tmp_path, counts):
    out = tmp_path / "report.json"

    scenario_report.main(
        ["--counts", str(count_file(tmp_path, counts)), "--count", "5", "--out", str(out)]
    )

    assert json.loads(out.read_text())["pd_seeds_per_band"] == 5
    assert not out.with_name("report.json.partial").exists()


@pytest.mark.parametrize("text", [None, "not json", "[]"])
def test_the_command_names_a_count_file_it_cannot_read(tmp_path, capsys, text):
    path = tmp_path / "counts.json"
    if text is not None:
        path.write_text(text)

    with pytest.raises(SystemExit):
        scenario_report.main(["--counts", str(path), "--out", str(tmp_path / "report.json")])

    assert "counts.json" in capsys.readouterr().err
