"""Promotion of a candidate trained on play moments (docs/contracts/play-moments.md): the
run's record says so, and the `play` cell is then required. Reports and records are made
up."""

import json
from pathlib import Path

import pytest
from test_promote import SHIPPED_HASH, champion_hash, promote_args, report

from ninelives import promote as promote_command
from ninelives.export import DEFAULT_POLICY_PATH, registration
from ninelives.model_registry import MODEL_NAME, PLAY_TAG, find_version
from ninelives.play_moments import record_training_start, trained_on_moments
from ninelives.run_tracking import open_store
from ninelives_sim import text_hash

MOMENTS = {"play_moments_hash": "cc", "play_moments_count": 100}


def run_folder(tmp_path: Path, name: str) -> Path:
    """A run folder as `train` leaves it: with its copy of the config."""
    folder = tmp_path / name
    folder.mkdir()
    (folder / "config.yaml").write_text("made up\n")
    return folder


def candidate(tmp_path: Path, run_id: str, moments: dict | None) -> str:
    """Registers, as `export --mlflow` does, a policy of a run folder that trained with or
    without moments; returns its hash."""
    run_dir = run_folder(tmp_path, run_id)
    record_training_start(run_dir, 0, moments, None)
    return exported(tmp_path, run_dir, run_id)


def exported(tmp_path: Path, run_dir: Path, run_id: str) -> str:
    """Registers a policy of `run_dir` as `export --mlflow` does; returns its hash."""
    policy = json.loads(DEFAULT_POLICY_PATH.read_text())
    policy["trained"]["run_id"] = run_id
    text = json.dumps(policy)
    registration(tmp_path / "store", run_dir)(text)
    return text_hash([text])


def play_cell(tmp_path: Path, policy_hash: str, success_rate: float) -> str:
    """A made-up `play` report."""
    data = {
        "cell": "play",
        "controller": "hybrid",
        "moments_hash": "cc",
        "physics_hash": "aa",
        "controller_config_hash": "bb",
        "policy_hash": policy_hash,
        "summary": {"episodes": 20, "success_rate": success_rate},
    }
    path = tmp_path / f"play-{policy_hash}.json"
    path.write_text(json.dumps(data))
    return str(path)


def cells(tmp_path: Path, policy_hash: str, success_rate: float, play: bool) -> list[str]:
    ordinary = [report(tmp_path, policy_hash, success_rate)]
    return ordinary + ([play_cell(tmp_path, policy_hash, success_rate)] if play else [])


def promote(tmp_path: Path, policy_hash: str, play: bool, *extra: str) -> None:
    better = cells(tmp_path, policy_hash, 0.6, play)
    shipped = cells(tmp_path, SHIPPED_HASH, 0.5, play)
    promote_command.main([*promote_args(tmp_path, better, shipped), *extra])


@pytest.mark.parametrize("extra", [[], ["--no-play"]])
def test_a_candidate_trained_on_moments_needs_the_play_cell_whatever_is_said(tmp_path, extra):
    policy = candidate(tmp_path, "with-moments", MOMENTS)

    with pytest.raises(SystemExit, match="trained on play moments"):
        promote(tmp_path, policy, False, *extra)


def test_no_play_is_refused_for_a_candidate_trained_on_moments_even_with_the_cell(tmp_path):
    policy = candidate(tmp_path, "with-moments", MOMENTS)

    with pytest.raises(SystemExit, match="--no-play"):
        promote(tmp_path, policy, True, "--no-play")


def test_a_candidate_trained_on_moments_is_promoted_on_both_kinds_of_cell(tmp_path):
    policy = candidate(tmp_path, "with-moments", MOMENTS)

    promote(tmp_path, policy, True)

    assert champion_hash(tmp_path) == policy


def test_a_candidate_recorded_without_moments_is_promoted_as_before(tmp_path):
    policy = candidate(tmp_path, "without", None)

    promote(tmp_path, policy, False)

    assert champion_hash(tmp_path) == policy


@pytest.mark.parametrize(("play", "extra"), [(False, ["--no-play"]), (True, [])])
def test_an_unrecorded_candidate_needs_the_cell_or_a_stated_no_play(tmp_path, play, extra):
    policy = candidate(tmp_path, "unrecorded", None)
    forget_the_record(tmp_path, policy)

    with pytest.raises(SystemExit, match="not recorded.*--no-play"):
        promote(tmp_path, policy, False)
    promote(tmp_path, policy, play, *extra)

    assert champion_hash(tmp_path) == policy


def forget_the_record(tmp_path: Path, policy_hash: str) -> None:
    """Makes the registered version look like one registered before runs recorded this."""
    client, _ = open_store(tmp_path / "store")
    version = find_version(client, policy_hash)
    client.delete_model_version_tag(MODEL_NAME, version.version, PLAY_TAG)


@pytest.mark.parametrize("checkpoint", ["best", "latest", "checkpoints/2000000"])
def test_a_warm_start_from_a_run_trained_on_moments_is_recorded_as_such(tmp_path, checkpoint):
    first, second, third = (run_folder(tmp_path, name) for name in ("first", "second", "third"))
    record_training_start(first, 0, MOMENTS, None)

    record_training_start(second, 0, None, first / checkpoint)
    record_training_start(third, 0, None, second / "best")

    assert trained_on_moments(second) is True and trained_on_moments(third) is True


def recorded_tag(tmp_path: Path, policy_hash: str) -> str | None:
    """The registered version's `PLAY_TAG`, None if it has none."""
    client, _ = open_store(tmp_path / "store")
    return find_version(client, policy_hash).tags.get(PLAY_TAG)


def test_a_warm_start_from_an_older_run_folder_without_a_record_says_false(tmp_path):
    older, second = run_folder(tmp_path, "older"), run_folder(tmp_path, "second")

    record_training_start(second, 0, None, older / "best")

    assert recorded_tag(tmp_path, exported(tmp_path, second, "second")) == "false"


def test_a_copied_checkpoint_leaves_the_history_unknown_through_later_warm_starts(tmp_path):
    second, third = run_folder(tmp_path, "second"), run_folder(tmp_path, "third")

    record_training_start(second, 0, None, tmp_path / "copied" / "best")
    record_training_start(third, 0, None, second / "latest")

    for run_dir in (second, third):
        policy = exported(tmp_path, run_dir, run_dir.name)
        assert recorded_tag(tmp_path, policy) is None


def test_training_on_moments_after_a_copied_checkpoint_says_true(tmp_path):
    second = run_folder(tmp_path, "second")

    record_training_start(second, 0, MOMENTS, tmp_path / "copied" / "best")

    assert recorded_tag(tmp_path, exported(tmp_path, second, "second")) == "true"


def test_exporting_from_a_folder_that_is_not_a_run_folder_says_nothing(tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()

    assert recorded_tag(tmp_path, exported(tmp_path, bare, "bare")) is None


@pytest.mark.parametrize(
    ("working_folder", "init_from"),
    [("first", "best"), ("first/best", "."), ("first/checkpoints/5", "../5")],
)
def test_a_relative_warm_start_path_finds_its_run_folder(
    tmp_path, monkeypatch, working_folder, init_from
):
    first, second = run_folder(tmp_path, "first"), run_folder(tmp_path, "second")
    record_training_start(first, 0, MOMENTS, None)
    (tmp_path / working_folder).mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path / working_folder)

    record_training_start(second, 0, None, Path(init_from))

    assert trained_on_moments(second) is True


def test_runs_that_never_saw_a_moment_record_nothing(tmp_path):
    first, second = run_folder(tmp_path, "first"), run_folder(tmp_path, "second")

    record_training_start(second, 0, None, first / "best")

    assert trained_on_moments(second) is False
