"""The whole-chain command: run once as a user would, then each step broken on purpose."""

import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from ninelives import replay_recording, whole_chain  # noqa: E402 - after the skips
from ninelives.mlflow_store import DEFAULT_STORE_DIR  # noqa: E402
from ninelives.sim_config import REPO_ROOT  # noqa: E402


@dataclass(frozen=True)
class Flown:
    """One real run of the command and what the protected places held around it."""

    out: Path
    exit_code: int
    printed: str
    errors: str
    before: dict[str, object]
    after: dict[str, object]


def folder_hashes(folder: Path) -> dict[str, str]:
    """Each file's SHA-256 by path; empty for a folder that does not exist."""
    return {
        str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def protected_state() -> dict[str, object]:
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return {
        "models": folder_hashes(REPO_ROOT / "models"),
        "registry": folder_hashes(DEFAULT_STORE_DIR),
        "git status": status.stdout,
    }


@pytest.fixture(scope="module")
def flown(tmp_path_factory: pytest.TempPathFactory) -> Flown:
    out = tmp_path_factory.mktemp("whole_chain") / "good"
    before = protected_state()
    done = subprocess.run(
        [sys.executable, "-m", "ninelives.whole_chain", "--out", str(out)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
    )
    return Flown(out, done.returncode, done.stdout, done.stderr, before, protected_state())


@pytest.fixture(scope="module")
def summary(flown: Flown) -> dict:
    assert flown.exit_code == 0, flown.errors
    return json.loads((flown.out / "summary.json").read_text())


def broken_copy(flown: Flown, tmp_path: Path) -> whole_chain.Chain:
    """A chain over a copy of the good run's folder, ready to have one step broken."""
    assert flown.exit_code == 0, flown.errors
    chain = whole_chain.prepare(whole_chain.DEFAULT_CONFIG, None, tmp_path / "broken")
    shutil.copytree(flown.out, chain.out, dirs_exist_ok=True)
    return chain


def run_step(chain: whole_chain.Chain, number: int) -> None:
    whole_chain.run_steps(chain, [whole_chain.STEPS[number - 1]])


def test_the_summary_times_every_step(summary: dict) -> None:
    assert list(summary["seconds"]) == [step.name for step in whole_chain.STEPS]
    assert all(seconds > 0 for seconds in summary["seconds"].values())
    assert summary["total_seconds"] == pytest.approx(sum(summary["seconds"].values()))


def test_the_summary_and_the_output_say_the_policy_is_only_a_test(
    flown: Flown, summary: dict
) -> None:
    assert summary["notice"] == whole_chain.NOTICE
    assert "only a test of the tools and flies badly" in summary["notice"]
    assert flown.printed.startswith(whole_chain.NOTICE)


def test_models_the_registry_and_the_checkout_are_untouched(flown: Flown) -> None:
    assert flown.before["models"]
    assert flown.after == flown.before


def test_the_scores_equal_the_two_eval_reports(flown: Flown, summary: dict) -> None:
    seeds = list(range(28_630_000, 28_630_100))
    for controller in ("pd", "ai"):
        path = flown.out / "results" / f"eval_{controller}_A_realistic.json"
        report = json.loads(path.read_text())
        assert summary["scores"][controller] == report["summary"]
        assert [row["seed"] for row in report["episodes"]] == seeds


def test_the_comparison_counts_equal_those_of_the_two_reports(flown: Flown, summary: dict) -> None:
    passed = {}
    for controller in ("pd", "ai"):
        path = flown.out / "results" / f"eval_{controller}_A_realistic.json"
        passed[controller] = [row["success"] for row in json.loads(path.read_text())["episodes"]]
    pairs = list(zip(passed["pd"], passed["ai"], strict=True))

    compared = summary["comparison"]

    assert compared["fixed"] == sum(new and not old for old, new in pairs)
    assert compared["broken"] == sum(old and not new for old, new in pairs)
    assert compared["verdict"] in ("better", "worse", "unclear")
    assert f"test policy against PD: {compared['verdict']}" in flown.printed


def test_the_recording_flown_again_shows_no_difference(flown: Flown, summary: dict) -> None:
    replayed = summary["replay"]

    difference = replay_recording.replay(Path(replayed["recording"]), flown.out / "policy.json")

    assert replayed["difference"] is None
    assert difference is None


def test_the_summary_names_every_hash(flown: Flown, summary: dict) -> None:
    assert set(summary["hashes"]) == {
        "git_sha",
        "settings_hash",
        "physics_hash",
        "controller_config_hash",
        "generator_config_hash",
        "car_model_hash",
        "policy_hash",
        "mujoco_version",
    }
    assert all(summary["hashes"].values())
    assert summary["largest_action_difference"] < whole_chain.PARITY_TOLERANCE


def test_a_failed_training_stops_the_command_at_step_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def diverge(*_: object) -> None:
        raise FloatingPointError("loss is NaN")

    monkeypatch.setattr(whole_chain.train, "learn_and_save", diverge)
    out = tmp_path / "out"

    with pytest.raises(SystemExit, match=r"^step 1 \(train\) failed: FloatingPointError"):
        whole_chain.main(["--out", str(out)])

    assert not (out / "policy.json").exists()
    assert not (out / "summary.json").exists()


def test_an_onnx_file_of_another_policy_fails_step_2(
    flown: Flown, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain = broken_copy(flown, tmp_path)
    convert = whole_chain.export.convert_to_onnx

    def convert_another_policy(policy_path: Path, onnx_path: Path) -> None:
        policy = json.loads(policy_path.read_text())
        policy["layers"][-1]["b"] = [bias + 0.5 for bias in policy["layers"][-1]["b"]]
        other = tmp_path / "other.json"
        other.write_text(json.dumps(policy))
        convert(other, onnx_path)

    monkeypatch.setattr(whole_chain.export, "convert_to_onnx", convert_another_policy)

    with pytest.raises(SystemExit, match=r"^step 2 \(export and ONNX parity\) failed: .* apart"):
        run_step(chain, 2)


def test_a_policy_for_other_observations_fails_step_3(flown: Flown, tmp_path: Path) -> None:
    chain = broken_copy(flown, tmp_path)
    policy = json.loads(chain.policy.read_text())
    policy["obs_schema_hash"] = "0" * 16
    chain.policy.write_text(json.dumps(policy))

    with pytest.raises(SystemExit, match=r"^step 3 \(score\) failed: .*schema"):
        run_step(chain, 3)


def test_a_used_recording_folder_fails_step_4(flown: Flown, tmp_path: Path) -> None:
    chain = broken_copy(flown, tmp_path)

    with pytest.raises(SystemExit, match=r"^step 4 \(record\) failed: .*empty"):
        run_step(chain, 4)


def test_a_changed_result_in_a_report_fails_step_5(flown: Flown, tmp_path: Path) -> None:
    chain = broken_copy(flown, tmp_path)
    shutil.rmtree(chain.out / "tables")
    report = json.loads(chain.report("pd").read_text())
    report["episodes"][0]["success"] = not report["episodes"][0]["success"]
    chain.report("pd").write_text(json.dumps(report))

    with pytest.raises(SystemExit, match=r"^step 5 \(run tables\) failed: .*in result"):
        run_step(chain, 5)


def test_a_replay_that_differs_fails_step_6(
    flown: Flown, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain = broken_copy(flown, tmp_path)
    monkeypatch.setattr(whole_chain.replay_recording, "replay", lambda *_: "step 7 differs")

    with pytest.raises(SystemExit, match=r"^step 6 \(replay\) failed: .*step 7 differs"):
        run_step(chain, 6)


def test_a_changed_policy_file_fails_step_6(flown: Flown, tmp_path: Path) -> None:
    chain = broken_copy(flown, tmp_path)
    chain.policy.write_text(chain.policy.read_text() + "\n")

    with pytest.raises(SystemExit, match=r"^step 6 \(replay\) failed: .*policy_hash"):
        run_step(chain, 6)


def test_a_page_folder_with_other_files_fails_step_7(flown: Flown, tmp_path: Path) -> None:
    chain = broken_copy(flown, tmp_path)
    shutil.rmtree(chain.page)
    chain.page.mkdir()
    (chain.page / "notes.txt").write_text("keep")

    with pytest.raises(SystemExit, match=r"^step 7 \(Runs page\) failed: .*not a data set"):
        run_step(chain, 7)

    assert (chain.page / "notes.txt").read_text() == "keep"


def test_tables_of_another_mujoco_fail_step_8(
    flown: Flown, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chain = broken_copy(flown, tmp_path)
    for path in (chain.out / "tables" / "runs").glob("*.parquet"):
        table = pq.read_table(path)
        if table["controller"][0].as_py() == "ai":
            column = table.column_names.index("mujoco_version")
            other = pa.array(["0.0.0"] * len(table))
            pq.write_table(table.set_column(column, "mujoco_version", other), path)

    with pytest.raises(SystemExit, match=r"^step 8 \(compare\) failed"):
        run_step(chain, 8)

    assert "mujoco_version differs" in capsys.readouterr().err


def test_an_existing_output_folder_is_refused_and_keeps_its_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "notes.txt").write_text("keep")

    with pytest.raises(SystemExit) as stopped:
        whole_chain.main(["--out", str(tmp_path)])

    assert stopped.value.code == 2
    assert "already exists" in capsys.readouterr().err
    assert [path.name for path in tmp_path.iterdir()] == ["notes.txt"]


@pytest.mark.parametrize(
    ("out", "reason"),
    [
        (REPO_ROOT / "models" / "whole-chain", "must not reach"),
        (DEFAULT_STORE_DIR / "whole-chain", "must not reach"),
        (REPO_ROOT / "results" / "whole-chain", "does not ignore"),
    ],
)
def test_a_folder_that_could_leak_the_test_policy_is_refused(out: Path, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        whole_chain.prepare(whole_chain.DEFAULT_CONFIG, None, out)

    assert not out.exists()


def test_a_setup_that_does_not_train_on_mujoco_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs mujoco"):
        whole_chain.prepare(REPO_ROOT / "configs" / "train" / "base.yaml", None, tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_a_setup_that_changes_the_car_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "small-tank.yaml"
    config.write_text("parts: {random_car: none}\nset: {air.realistic.tank_capacity_kg: 200.0}\n")

    with pytest.raises(ValueError, match="changes modes_toml of car 'current'"):
        whole_chain.prepare(config, None, tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_the_chosen_car_reaches_training_and_every_later_step(tmp_path: Path) -> None:
    chain = whole_chain.prepare(whole_chain.DEFAULT_CONFIG, "reported", tmp_path / "out")

    assert chain.train_settings == ("car.name=reported",)
    assert chain.inputs.car == "reported"
    assert chain.report("ai").name == "eval_ai_A_realistic_reported.json"
