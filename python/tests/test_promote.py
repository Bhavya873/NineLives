"""Promotion tests (SPEC §9.13): the champion alias moves only when the keep rule passes on
comparable eval reports. The reports are made up, with real policy hashes; the registry is
a real store under tmp_path."""

import json
import logging
from pathlib import Path

import pytest
from mlflow import MlflowClient

from ninelives.export import DEFAULT_POLICY_PATH
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.model_registry import CHAMPION_ALIAS, MODEL_NAME, register_policy
from ninelives.promote import main
from ninelives.run_tracking import open_store
from ninelives_sim import text_hash

SHIPPED_HASH = text_hash([DEFAULT_POLICY_PATH.read_text()])


def registered(tmp_path: Path, run_id: str) -> str:
    """Registers a copy of the shipped policy renamed to `run_id`; returns its hash."""
    policy = json.loads(DEFAULT_POLICY_PATH.read_text())
    policy["trained"]["run_id"] = run_id
    text = json.dumps(policy)
    client, _ = open_store(tmp_path / "store")
    register_policy(client, tmp_path / "store", text, None, trained_on_play_moments=False)
    return text_hash([text])


def report(
    tmp_path: Path, policy_hash: str, success_rate: float, stage: str = "A", **changes: object
) -> str:
    """Writes one made-up eval report and returns its path; `changes` replace fields."""
    data = {
        "controller": "ai",
        "stage": stage,
        "mode": "realistic",
        "first_seed": 0,
        "randomized": False,
        "widened": True,
        "physics_hash": "aa",
        "controller_config_hash": "bb",
        "policy_hash": policy_hash,
        "git_sha": policy_hash,  # Differs between sides, which is allowed.
        "summary": {"episodes": 100, "success_rate": success_rate},
    }
    for name, value in changes.items():
        if name == "episodes":
            data["summary"]["episodes"] = value
        else:
            data[name] = value
    number = len(list(tmp_path.glob("report-*.json")))
    path = tmp_path / f"report-{number}.json"
    path.write_text(json.dumps(data))
    return str(path)


def promote(tmp_path: Path, candidate: list[str], best: list[str], margin: str = "2") -> None:
    main(promote_args(tmp_path, candidate, best, margin))


def promote_args(tmp_path: Path, candidate: list[str], best: list[str], margin: str = "2") -> list:
    """The command line that promotes `candidate` over `best` in the test store."""
    store = str(tmp_path / "store")
    return ["--report", *candidate, "--best", *best, "--margin", margin, "--mlflow", store]


def champion_hash(tmp_path: Path) -> str | None:
    client = MlflowClient(tracking_uri=f"sqlite:///{tmp_path / 'store' / 'mlflow.db'}")
    number = client.get_registered_model(MODEL_NAME).aliases.get(CHAMPION_ALIAS)
    if number is None:
        return None
    return client.get_model_version(MODEL_NAME, number).tags["policy_hash"]


def with_champion(tmp_path: Path) -> str:
    """A store whose champion is a registered policy; returns that policy's hash."""
    champion = registered(tmp_path, "champion")
    promote(tmp_path, [report(tmp_path, champion, 0.6)], [report(tmp_path, SHIPPED_HASH, 0.5)])
    assert champion_hash(tmp_path) == champion
    return champion


def test_the_first_champion_is_set_when_it_beats_the_shipped_policy(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    candidate = registered(tmp_path, "first")

    promote(tmp_path, [report(tmp_path, candidate, 0.6)], [report(tmp_path, SHIPPED_HASH, 0.5)])

    assert champion_hash(tmp_path) == candidate
    assert "version 1 is the champion: the mean gained 10 points" in caplog.text


def test_a_better_policy_replaces_the_champion(tmp_path):
    champion = with_champion(tmp_path)
    better = registered(tmp_path, "better")

    promote(
        tmp_path,
        [report(tmp_path, better, 0.7), report(tmp_path, better, 0.79, stage="B")],
        [report(tmp_path, champion, 0.6), report(tmp_path, champion, 0.8, stage="B")],
    )

    assert champion_hash(tmp_path) == better


@pytest.mark.parametrize(
    ("stage_a", "stage_b", "reason"),
    [
        (0.61, 0.8, "gain too small"),
        (0.9, 0.78, "stage loss: B_realistic lost 2 points"),
    ],
)
def test_a_candidate_that_fails_the_rule_is_refused_and_the_champion_stays(
    tmp_path, stage_a, stage_b, reason
):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")

    with pytest.raises(SystemExit, match=f"not promoted: {reason}"):
        promote(
            tmp_path,
            [report(tmp_path, candidate, stage_a), report(tmp_path, candidate, stage_b, "B")],
            [report(tmp_path, champion, 0.6), report(tmp_path, champion, 0.8, "B")],
        )

    assert champion_hash(tmp_path) == champion


def test_a_cell_the_candidate_was_not_scored_on_is_refused_by_the_rule(tmp_path):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")

    with pytest.raises(SystemExit, match="candidate has no cell B_realistic"):
        promote(
            tmp_path,
            [report(tmp_path, candidate, 0.9)],
            [report(tmp_path, champion, 0.6), report(tmp_path, champion, 0.8, "B")],
        )

    assert champion_hash(tmp_path) == champion


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("controller", "hybrid"),
        ("first_seed", 1),
        ("episodes", 99),
        ("randomized", True),
        ("widened", False),
        ("physics_hash", "cc"),
        ("controller_config_hash", "cc"),
        ("simulator", "mujoco"),
        ("mujoco_version", "4.2.0"),
        ("car_model_hash", "cc"),
        ("obstacles_hash", "cc"),
    ],
)
def test_reports_scored_differently_are_refused(tmp_path, change, value):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")
    changed = report(tmp_path, candidate, 0.9, **{change: value})

    with pytest.raises(SystemExit, match=f"{changed} cannot be compared .*: {change} is"):
        promote(tmp_path, [changed], [report(tmp_path, champion, 0.6)])

    assert champion_hash(tmp_path) == champion


def test_best_reports_of_another_policy_than_the_champion_are_refused(tmp_path):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")

    with pytest.raises(SystemExit, match="they must be of the champion, version 1"):
        promote(
            tmp_path,
            [report(tmp_path, candidate, 0.9)],
            [report(tmp_path, SHIPPED_HASH, 0.5)],
        )

    assert champion_hash(tmp_path) == champion


def test_without_a_champion_the_best_reports_must_be_of_the_shipped_policy(tmp_path):
    candidate = registered(tmp_path, "candidate")

    with pytest.raises(SystemExit, match="of the shipped policy.json"):
        promote(tmp_path, [report(tmp_path, candidate, 0.9)], [report(tmp_path, "cc", 0.5)])

    assert champion_hash(tmp_path) is None


def test_a_policy_that_was_not_registered_is_refused(tmp_path):
    champion = with_champion(tmp_path)

    with pytest.raises(SystemExit, match="is not registered"):
        promote(tmp_path, [report(tmp_path, "cc", 0.9)], [report(tmp_path, champion, 0.6)])

    assert champion_hash(tmp_path) == champion


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "cannot read"),
        ("not json", "cannot read"),
        ("[]", "is not an eval report"),
        ('{"summary": {}}', "is not an eval report"),
    ],
)
def test_a_file_that_is_not_an_eval_report_is_named(tmp_path, content, message):
    path = tmp_path / "bad.json"
    if content is not None:
        path.write_text(content)

    with pytest.raises(SystemExit, match=message) as refusal:
        promote(tmp_path, [str(path)], [str(path)])

    assert str(path) in str(refusal.value)


@pytest.mark.parametrize("policy_hash", [None, "x' or name='y"])
def test_a_report_without_a_usable_policy_hash_is_refused(tmp_path, policy_hash):
    path = report(tmp_path, policy_hash, 0.9)

    with pytest.raises(SystemExit, match="has no policy_hash"):
        promote(tmp_path, [path], [path])


@pytest.mark.parametrize(
    ("second_hash", "message"),
    [("cc", "different policies"), ("dd", "repeats the cell A_realistic")],
)
def test_one_side_must_be_one_policy_with_each_cell_once(tmp_path, second_hash, message):
    side = [report(tmp_path, "dd", 0.9), report(tmp_path, second_hash, 0.9)]

    with pytest.raises(SystemExit, match=message):
        promote(tmp_path, side, side)


@pytest.mark.parametrize("margin", ["0", "-1", "nan"])
def test_a_margin_that_is_not_above_zero_is_refused(tmp_path, margin):
    path = report(tmp_path, "cc", 0.9)

    with pytest.raises(SystemExit, match="--margin"):
        promote(tmp_path, [path], [path], margin)


def test_a_folder_without_a_store_is_refused_and_left_empty(tmp_path):
    path = report(tmp_path, "cc", 0.9)

    with pytest.raises(SystemExit, match="has no MLflow store"):
        promote(tmp_path, [path], [path])

    assert not (tmp_path / "store").exists()


def flown(platform: str = "Darwin-arm64", **flights: str) -> dict:
    """A made-up physics fingerprint of the flights "flip" and "hop"."""
    hashes = {"flip": "1", "hop": "2", **flights}
    return PhysicsFingerprint(platform, "4.2.0", tuple(sorted(hashes.items()))).to_dict()


def mujoco_report(tmp_path: Path, policy_hash: str, rate: float, stored: dict | None) -> str:
    changes = {} if stored is None else {"physics_fingerprint": stored}
    return report(tmp_path, policy_hash, rate, simulator="mujoco", **changes)


def test_mujoco_reports_of_the_same_physics_promote(tmp_path):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")

    promote(
        tmp_path,
        [mujoco_report(tmp_path, candidate, 0.9, flown())],
        [mujoco_report(tmp_path, champion, 0.6, flown())],
    )

    assert champion_hash(tmp_path) == candidate


@pytest.mark.parametrize(
    ("best", "new", "message"),
    [
        (flown(), flown(hop="3"), "the physics changed in hop$"),
        (flown(), flown(platform="Linux-x86_64"), "never compared across platforms"),
        (None, flown(), r"report-3.json: no fingerprint, so"),
        (flown(), None, r"report-2.json: no fingerprint, so"),
        (None, None, r"report-3.json and .*report-2.json: no fingerprint"),
        ({"hash": "0"}, flown(), "is not an eval report: .*physics_fingerprint"),
    ],
    ids=["changed", "platform", "best_missing", "candidate_missing", "both_missing", "damaged"],
)
def test_mujoco_reports_of_other_or_unknown_physics_are_refused(tmp_path, best, new, message):
    champion = with_champion(tmp_path)
    candidate = registered(tmp_path, "candidate")
    changed = mujoco_report(tmp_path, candidate, 0.9, new)
    old = mujoco_report(tmp_path, champion, 0.6, best)

    with pytest.raises(SystemExit, match=message):
        promote(tmp_path, [changed], [old])

    assert champion_hash(tmp_path) == champion
