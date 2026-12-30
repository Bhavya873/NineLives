"""Training on shared moments (docs/contracts/play-moments.md): the split, the training
starts, the config, the `play` eval cell and promotion. Every moment here is made up."""

import json

import numpy as np
import pytest
import yaml
from play_helpers import made_up_file, made_up_jsonl, made_up_line

from ninelives import eval_play
from ninelives.callbacks import CurriculumCallback
from ninelives.model_registry import PLAY_TAG
from ninelives.play_moments import as_jsonl, parse_moments, read_moments
from ninelives.promote import check_comparable, read_side
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.run_tracking import open_store
from ninelives.sim_config import CONFIGS_DIR, load_sim_config
from ninelives.train import make_vec_env, train
from ninelives.train_config import load_train_config
from ninelives_sim import BatchedSim, policy_actions, text_hash


def test_moments_split_by_id_and_stay_on_their_side_as_the_file_grows():
    few = parse_moments(made_up_jsonl(20))
    more = parse_moments(made_up_jsonl(30))

    held_out = {m.moment_id for m in more if int(m.moment_id, 16) % 5 == 0}

    assert more[:20] == few
    assert 0 < len(held_out) < 30


def test_a_file_keeps_each_moment_once_and_records_only_its_hash_and_count(tmp_path):
    path = tmp_path / "moments.jsonl"
    path.write_text(made_up_jsonl(30) + made_up_line(0) + "\n")

    moments = read_moments(path)

    assert len(moments.moments) == 30
    assert sorted(moments.training() + moments.held_out(), key=repr) == sorted(
        moments.moments, key=repr
    )
    assert moments.record() == {
        "play_moments_hash": text_hash([path.read_text()]),
        "play_moments_count": 30,
    }


def test_a_bad_line_is_refused_with_its_number(tmp_path):
    path = tmp_path / "moments.jsonl"
    path.write_text(made_up_jsonl(2) + '{"v":1}\n')

    with pytest.raises(ValueError, match=r"moments\.jsonl: play moments line 3"):
        read_moments(path)
    with pytest.raises(ValueError, match="play moments line 3"):
        BatchedSim(1, load_sim_config(), 0).set_play_moments(path.read_text(), 0.5)


def run_batch(sim: BatchedSim, steps: int = 600) -> list[bytes | str]:
    """Everything `steps` steps of the shipped policy produce in `sim`, as comparable
    values."""
    policy = DEFAULT_POLICY_PATH.read_text()
    observations = sim.reset()
    seen: list[bytes | str] = [observations.tobytes()]
    for _ in range(steps):
        actions = policy_actions(policy, observations)
        observations, rewards, terminated, truncated, info = sim.step(actions)
        seen += [a.tobytes() for a in (observations, rewards, terminated, truncated)]
        seen.append(json.dumps(info["episode"]))
    return seen


def finished_rows(seen: list[bytes | str]) -> list[dict]:
    episodes = [row for value in seen if isinstance(value, str) for row in json.loads(value)]
    return [json.loads(row) for row in episodes if row is not None]


@pytest.mark.parametrize("controller", [None, "hybrid"])
def test_a_share_of_zero_leaves_every_bit_as_without_moments(controller):
    config = load_sim_config(stage="F", randomize=True, controller=controller)
    plain = BatchedSim(4, config, 7)
    with_moments = BatchedSim(4, config, 7)
    with_moments.set_play_moments(made_up_jsonl(), 0.0)

    seen = run_batch(plain)

    assert run_batch(with_moments) == seen
    assert not any("play_moment" in row for row in finished_rows(seen))


def test_hybrid_training_starts_from_the_given_moments_and_repeats():
    moments = parse_moments(made_up_jsonl())
    training = [m for m in moments if int(m.moment_id, 16) % 5 != 0]
    config = load_sim_config(stage="F", controller="hybrid")
    sims = [BatchedSim(4, config, 3), BatchedSim(4, config, 3)]
    for sim in sims:
        sim.set_play_moments(as_jsonl(training), 0.5)

    first, second = run_batch(sims[0], 900), run_batch(sims[1], 900)

    assert first == second
    rows = finished_rows(first)
    ids = {row["play_moment"] for row in rows if "play_moment" in row}
    assert ids and ids <= {m.moment_id for m in training}
    assert any("play_moment" not in row for row in rows)


class Notes:
    """A stand-in curriculum that keeps what it is told."""

    def __init__(self) -> None:
        self.episodes: list[dict] = []

    def note(self, episode: dict) -> bool:
        self.episodes.append(episode)
        return True


def test_an_episode_from_a_moment_counts_for_no_stage():
    curriculum = Notes()
    state = type("State", (), {"curriculum": curriculum})()
    callback = CurriculumCallback(state, promote_from_training=False)
    ordinary = {"stage": "A", "success": True}
    from_moment = {"stage": "A", "success": True, "play_moment": "00"}
    callback.locals = {"infos": [{"nl_episode": ordinary}, {"nl_episode": from_moment}, {}]}

    callback._on_step()

    assert curriculum.episodes == [ordinary]
    assert callback.play_episodes == [from_moment]


def train_config(tmp_path, play: object) -> object:
    """The base config shrunk to seconds, under the Hybrid gate, with `play_moments`."""
    config = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    config["total_steps"] = 2048
    config["ppo"].update({"n_envs": 8, "n_steps": 128, "batch_size": 256, "n_epochs": 1})
    config["checkpoint"].update({"every_steps": 10_000, "eval_episodes": 2})
    config["controller"] = "hybrid"
    config["curriculum"]["start_at_hardest"] = True
    config["play_moments"] = play
    path = tmp_path / "play.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


@pytest.mark.parametrize(
    ("play", "message"),
    [
        ({"file": "no/such.jsonl", "share": 0.5}, "does not exist"),
        ({"file": "x", "share": 0.0}, "share must be above 0"),
        ({"file": "x", "share": 0.5, "shares": 1}, "unknown play_moments settings"),
        ({"file": "x"}, "share"),
    ],
)
def test_a_bad_play_moments_section_is_refused(tmp_path, play, message):
    with pytest.raises(ValueError, match=message):
        load_train_config(train_config(tmp_path, play))


def test_a_tiny_run_trains_with_moments_and_records_only_their_hash_and_count(tmp_path):
    moments = made_up_file(tmp_path)
    config = train_config(tmp_path, {"file": str(moments), "share": 0.5})

    store = str(tmp_path / "store")
    args = ["--config", str(config), "--run-id", "tiny", "--runs-dir", str(tmp_path)]

    state = train([*args, "--mlflow", store])

    assert state.steps >= 2048
    lines = (tmp_path / "tiny" / "play_moments.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in lines] == [{"steps": 0, **read_moments(moments).record()}]
    [version] = open_store(tmp_path / "store")[0].search_model_versions("")
    assert version.tags[PLAY_TAG] == "true"


def test_no_held_out_moment_reaches_the_training_environments(tmp_path, monkeypatch):
    moments = read_moments(made_up_file(tmp_path))
    config = load_train_config(train_config(tmp_path, {"file": str(moments.path), "share": 0.5}))
    given: dict = {}

    class RecordingEnv:
        def __init__(self, *args, **settings):
            given.update(settings)

    monkeypatch.setattr("ninelives.train.NineLivesVecEnv", RecordingEnv)
    make_vec_env(config)

    lines, _ = given["play_moments"]
    reached = {moment.moment_id for moment in parse_moments(lines)}
    assert moments.held_out()
    assert not reached & {moment.moment_id for moment in moments.held_out()}
    assert reached == {moment.moment_id for moment in moments.training()}


def play_report(moments, out) -> object:
    """Scores the shipped Hybrid on the held-out moments; returns the report's path."""
    args = ["--moments", str(moments), "--out", str(out)]
    eval_play.main(args)
    return out / "eval_hybrid_play.json"


def held_out_file(folder, count):
    """A moments file with exactly `count` held-out made-up moments."""
    held_out = parse_moments(made_up_jsonl(300))
    held_out = [m for m in held_out if int(m.moment_id, 16) % 5 == 0][:count]
    path = folder / "held_out.jsonl"
    path.write_text(as_jsonl(held_out))
    return path


def test_too_few_held_out_moments_are_not_scored(tmp_path):
    moments = held_out_file(tmp_path, 19)

    with pytest.raises(SystemExit, match="has 19 held-out moments.*at least 20"):
        play_report(moments, tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_20_held_out_moments_are_enough(tmp_path):
    report = play_report(held_out_file(tmp_path, 20), tmp_path / "out")

    assert json.loads(report.read_text())["summary"]["episodes"] == 20


def test_the_play_cell_flies_only_held_out_moments_and_names_the_file(tmp_path):
    moments = made_up_file(tmp_path)

    report = json.loads(play_report(moments, tmp_path / "out").read_text())

    held_out = [m.moment_id for m in read_moments(moments).held_out()]
    assert [row["id"] for row in report["episodes"]] == held_out
    assert report["summary"]["episodes"] == len(held_out)
    assert report["moments_hash"] == text_hash([moments.read_text()])
    assert report["policy_hash"] == text_hash([DEFAULT_POLICY_PATH.read_text()])


def test_promote_compares_play_cells_only_on_the_same_moments(tmp_path):
    first = play_report(made_up_file(tmp_path), tmp_path / "first")
    other = tmp_path / "other"
    other.mkdir()
    second = play_report(made_up_file(other, 160), other)

    best = read_side([first])

    assert list(best) == ["play"]
    check_comparable(best, read_side([first]))
    with pytest.raises(SystemExit, match="moments_hash"):
        check_comparable(best, read_side([second]))


def test_the_same_policy_scores_the_same_on_the_play_cell(tmp_path):
    moments = made_up_file(tmp_path)

    first = json.loads(play_report(moments, tmp_path / "a").read_text())
    second = json.loads(play_report(moments, tmp_path / "b").read_text())

    assert np.array_equal(first["episodes"], second["episodes"])
