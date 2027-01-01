"""ONNX export tests (SPEC §9.12): ONNX Runtime acts like SB3 and the Rust forward pass,
the file says where it came from, and the command refuses what it cannot convert."""

import json
import sys

import numpy as np
import onnxruntime
import pytest
import torch
from policy_helpers import OBS_DIM, random_observations, random_policy

from ninelives.export import export_policy
from ninelives.export import main as export_main
from ninelives.onnx_parity import PARITY_TOLERANCE
from ninelives.onnx_policy import onnx_model
from ninelives.run_files import DEFAULT_POLICY_PATH, save_checkpoint
from ninelives_sim import policy_actions, text_hash


def observations_with_clipping() -> np.ndarray:
    """1000 observations, the last 200 far enough out to hit the normalizer's clip."""
    observations = random_observations(1000)
    observations[800:] *= 20.0
    return observations


def session_for(model_source: str | bytes) -> onnxruntime.InferenceSession:
    return onnxruntime.InferenceSession(model_source, providers=["CPUExecutionProvider"])


def onnx_actions(session: onnxruntime.InferenceSession, observations: np.ndarray) -> np.ndarray:
    return session.run(["actions"], {"observations": observations})[0]


def largest_difference(first: np.ndarray, second: np.ndarray) -> float:
    assert first.shape == second.shape
    return float(np.abs(first - second).max())


def test_onnx_runtime_matches_sb3_and_rust_on_1000_observations_with_clipping():
    model, normalizer = random_policy()
    policy_json = json.dumps(export_policy(model, normalizer, "parity"))
    observations = observations_with_clipping()

    actions = onnx_actions(session_for(onnx_model(policy_json).SerializeToString()), observations)

    sb3_actions, _ = model.predict(normalizer.normalize_obs(observations), deterministic=True)
    rust_actions = policy_actions(policy_json, observations)
    onnx_to_sb3 = largest_difference(actions, sb3_actions)
    onnx_to_rust = largest_difference(actions, rust_actions)
    # All three pairs and torch's kernel, so a failure on another machine names the odd one out.
    differences = (
        f"ONNX-SB3 {onnx_to_sb3:.2g}, ONNX-Rust {onnx_to_rust:.2g}, "
        f"SB3-Rust {largest_difference(sb3_actions, rust_actions):.2g}, "
        f"torch CPU {torch.backends.cpu.get_cpu_capability()}"
    )
    assert onnx_to_sb3 < PARITY_TOLERANCE, differences
    assert onnx_to_rust < PARITY_TOLERANCE, differences
    scaled = (observations - normalizer.obs_rms.mean) / np.sqrt(normalizer.obs_rms.var)
    assert (np.abs(scaled) > normalizer.clip_obs).any(), "no observation reaches the clip"
    assert (np.abs(actions) == 1.0).any() and (np.abs(actions) < 1.0).any()


def test_the_shipped_policy_converts_without_a_checkpoint_and_is_left_unchanged(tmp_path):
    before = DEFAULT_POLICY_PATH.read_bytes()
    out = tmp_path / "onnx" / "policy.onnx"

    export_main(["--onnx", str(out)])

    assert DEFAULT_POLICY_PATH.read_bytes() == before
    observations = observations_with_clipping()
    rust_actions = policy_actions(before.decode(), observations)
    assert largest_difference(onnx_actions(session_for(str(out)), observations), rust_actions) < (
        PARITY_TOLERANCE
    )


def test_the_onnx_file_says_which_policy_it_holds(tmp_path):
    out = tmp_path / "policy.onnx"

    export_main(["--onnx", str(out)])

    policy_text = DEFAULT_POLICY_PATH.read_text()
    policy = json.loads(policy_text)
    assert session_for(str(out)).get_modelmeta().custom_metadata_map == {
        "run_id": policy["trained"]["run_id"],
        "steps": str(policy["trained"]["steps"]),
        "git_sha": policy["trained"]["git_sha"],
        "obs_schema_hash": policy["obs_schema_hash"],
        "policy_hash": text_hash([policy_text]),
    }


def test_one_session_takes_any_batch_size():
    policy_json = DEFAULT_POLICY_PATH.read_text()
    session = session_for(onnx_model(policy_json).SerializeToString())

    assert session.get_inputs()[0].shape == ["batch", OBS_DIM]
    assert session.get_outputs()[0].shape == ["batch", 10]
    for count in (1, 7, 1000):
        observations = random_observations(count)
        rust_actions = policy_actions(policy_json, observations)
        assert largest_difference(onnx_actions(session, observations), rust_actions) < (
            PARITY_TOLERANCE
        )


def test_exporting_a_run_writes_the_json_and_the_onnx_of_that_json(tmp_path):
    model, normalizer = random_policy()
    run_dir = tmp_path / "run"
    save_checkpoint(run_dir / "latest", model, normalizer)
    out, onnx_out = tmp_path / "policy.json", tmp_path / "policy.onnx"

    export_main(
        ["--run", str(run_dir), "--checkpoint", "latest", "--out", str(out)]
        + ["--onnx", str(onnx_out)]
    )

    session = session_for(str(onnx_out))
    assert session.get_modelmeta().custom_metadata_map["policy_hash"] == text_hash(
        [out.read_text()]
    )
    observations = random_observations(5)
    sb3_actions, _ = model.predict(normalizer.normalize_obs(observations), deterministic=True)
    assert largest_difference(onnx_actions(session, observations), sb3_actions) < PARITY_TOLERANCE


def test_another_policy_file_can_be_converted(tmp_path):
    model, normalizer = random_policy()
    source = tmp_path / "other.json"
    source.write_text(json.dumps(export_policy(model, normalizer, "other")))

    export_main(["--policy", str(source), "--onnx", str(tmp_path / "other.onnx")])

    metadata = session_for(str(tmp_path / "other.onnx")).get_modelmeta().custom_metadata_map
    assert metadata["run_id"] == "other"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([], "--run is required"),
        (["--onnx", "policy.json"], "must name a .onnx file"),
        (["--onnx", "p.onnx", "--viewer-curve"], "does not go with --viewer-curve"),
        (["--policy", "p.json"], "without --run"),
        (["--policy", "p.json", "--onnx", "p.onnx", "--run", "runs/x"], "without --run"),
        (["--onnx", "p.onnx", "--out", "p.json"], "need --run"),
        (["--onnx", "p.onnx", "--checkpoint", "latest"], "need --run"),
        (["--onnx", "p.onnx", "--viewer"], "need --run"),
    ],
)
def test_options_that_do_not_go_together_are_refused(options, message, capsys):
    with pytest.raises(SystemExit):
        export_main(options)

    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda policy: policy.pop("trained"), "'trained' must have"),
        (lambda policy: policy["trained"].pop("git_sha"), "'trained' must have"),
        (lambda policy: policy.update(obs_schema_hash="0" * 16), "obs_schema_hash"),
        (lambda policy: policy["layers"][0]["w"].pop(), "in × out"),
    ],
)
def test_a_policy_that_cannot_be_converted_is_named_and_writes_nothing(tmp_path, change, message):
    policy = json.loads(DEFAULT_POLICY_PATH.read_text())
    change(policy)
    source, out = tmp_path / "bad.json", tmp_path / "bad.onnx"
    source.write_text(json.dumps(policy))

    with pytest.raises(SystemExit) as refusal:
        export_main(["--policy", str(source), "--onnx", str(out)])

    assert str(source) in str(refusal.value) and message in str(refusal.value)
    assert not out.exists()


def test_a_missing_policy_file_is_reported(tmp_path):
    with pytest.raises(SystemExit, match="missing.json"):
        export_main(
            ["--policy", str(tmp_path / "missing.json"), "--onnx", str(tmp_path / "p.onnx")]
        )


def test_without_the_onnx_package_the_command_says_how_to_install_it(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "ninelives.onnx_policy")
    monkeypatch.setitem(sys.modules, "onnx", None)

    with pytest.raises(SystemExit, match=r'pip install -e "python\[dev\]"'):
        export_main(["--onnx", str(tmp_path / "policy.onnx")])
