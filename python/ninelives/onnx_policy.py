"""Converts a policy file (SPEC §9.12) to ONNX: raw observations in, final actions out.
The graph is built from the policy JSON, so a committed policy needs no checkpoint.
`python -m ninelives.export --onnx` is the command that calls it.
"""

import json
from pathlib import Path
from typing import Any

import numpy as np
from onnx import ModelProto, TensorProto, checker, helper, numpy_helper

from ninelives_sim import obs_spec, policy_actions, text_hash

# Old enough for older ONNX runtimes to load the file.
OPSET = 17
IR_VERSION = 8
INPUT_NAME = "observations"
OUTPUT_NAME = "actions"
TRAINED_KEYS = ("run_id", "steps", "git_sha")


def write_onnx(policy_json: str, path: Path) -> None:
    """Writes the ONNX form of the policy file text `policy_json` to `path`."""
    model = onnx_model(policy_json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(model.SerializeToString())


def onnx_model(policy_json: str) -> ModelProto:
    """The checked ONNX model of a policy file, with its provenance as metadata.
    Raises ValueError if the game could not load the file."""
    # No observations to fly: this only runs Rust's format, schema and size checks.
    policy_actions(policy_json, np.zeros((0, len(obs_spec())), dtype=np.float32))
    policy = json.loads(policy_json)
    metadata = policy_metadata(policy, policy_json)
    model = helper.make_model(
        policy_graph(policy),
        producer_name="ninelives",
        opset_imports=[helper.make_opsetid("", OPSET)],
    )
    model.ir_version = IR_VERSION
    helper.set_model_props(model, metadata)
    checker.check_model(model, full_check=True)
    return model


def policy_metadata(policy: dict[str, Any], policy_json: str) -> dict[str, str]:
    """Where the policy came from: its `trained` block, schema hash and file hash."""
    trained = policy.get("trained")
    if not isinstance(trained, dict) or any(key not in trained for key in TRAINED_KEYS):
        raise ValueError(f"policy.json: 'trained' must have {', '.join(TRAINED_KEYS)}")
    metadata = {key: str(trained[key]) for key in TRAINED_KEYS}
    metadata["obs_schema_hash"] = policy["obs_schema_hash"]
    metadata["policy_hash"] = text_hash([policy_json])
    return metadata


def policy_graph(policy: dict[str, Any]) -> helper.GraphProto:
    """Normalize, clip, the dense layers, then the action clip: the same steps, in
    float32, as the Rust forward pass (crates/nl-policy)."""
    norm = policy["obs_norm"]
    scale = np.sqrt(np.float32(norm["var"]) + np.float32(norm["eps"]))
    constants = {
        "obs_mean": np.float32(norm["mean"]),
        "obs_scale": scale,
        "obs_low": np.float32(-norm["clip"]),
        "obs_high": np.float32(norm["clip"]),
        "action_low": np.float32(-1),
        "action_high": np.float32(1),
    }
    nodes = [
        helper.make_node("Sub", [INPUT_NAME, "obs_mean"], ["centered"]),
        helper.make_node("Div", ["centered", "obs_scale"], ["scaled"]),
        helper.make_node("Clip", ["scaled", "obs_low", "obs_high"], ["normalized"]),
    ]
    values = "normalized"
    for number, layer in enumerate(policy["layers"]):
        values = add_layer(nodes, constants, number, layer, values)
    nodes.append(helper.make_node("Clip", [values, "action_low", "action_high"], [OUTPUT_NAME]))
    return helper.make_graph(
        nodes,
        "ninelives-policy",
        [batch_of(INPUT_NAME, policy["obs_dim"])],
        [batch_of(OUTPUT_NAME, policy["act_dim"])],
        initializer=[numpy_helper.from_array(value, name) for name, value in constants.items()],
    )


def add_layer(
    nodes: list[helper.NodeProto],
    constants: dict[str, np.ndarray],
    number: int,
    layer: dict[str, Any],
    values: str,
) -> str:
    """Appends dense layer `number`, fed by `values`; returns its output's name."""
    weights, biases, output = f"weights_{number}", f"biases_{number}", f"sum_{number}"
    constants[weights] = np.float32(layer["w"]).reshape(layer["out"], layer["in"])
    constants[biases] = np.float32(layer["b"])
    # transB: the file's weights are `out × in`.
    nodes.append(helper.make_node("Gemm", [values, weights, biases], [output], transB=1))
    if layer["act"] != "tanh":
        return output
    nodes.append(helper.make_node("Tanh", [output], [f"tanh_{number}"]))
    return f"tanh_{number}"


def batch_of(name: str, width: int) -> helper.ValueInfoProto:
    """A float32 input or output of any number of rows, `width` values each."""
    return helper.make_tensor_value_info(name, TensorProto.FLOAT, ["batch", width])
