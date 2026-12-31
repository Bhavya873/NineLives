"""Builds the JSON that configures `ninelives_sim.BatchedSim`.

The Rust module never reads files: this reads the repo's `configs/*.toml` and
`configs/pieces.json` and passes their text, plus the mode and stage to run (see
crates/nl-py/src/config.rs).
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from ninelives.toml_edit import set_toml_value

# python/ninelives/sim_config.py -> the repo root is three levels up.
REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIGS_DIR = REPO_ROOT / "configs"
# The physics a batch of training or eval cars can run on: the game's Rapier, or MuJoCo
# (ADR-004).
SIMULATORS = ("rapier", "mujoco")


@dataclass(frozen=True)
class CarFiles:
    """The files that make one car: its vehicle and modes configs and its URDF."""

    vehicle: Path
    modes: Path
    urdf: Path


DEFAULT_CAR = "current"
# "reported" is built from published figures (docs/reported-car.md).
CARS = {
    DEFAULT_CAR: CarFiles(
        CONFIGS_DIR / "vehicle.toml",
        CONFIGS_DIR / "modes.toml",
        REPO_ROOT / "assets" / "car" / "car.urdf",
    ),
    "reported": CarFiles(
        CONFIGS_DIR / "vehicle_reported.toml",
        CONFIGS_DIR / "modes_reported.toml",
        REPO_ROOT / "assets" / "car" / "car_reported.urdf",
    ),
}


def car_files(car: str) -> CarFiles:
    """The files of the car named `car`."""
    if car not in CARS:
        raise ValueError(f"car must be one of {tuple(CARS)}, not {car!r}")
    return CARS[car]


@dataclass(frozen=True)
class SimInputs:
    """The texts that make a car and its world, read once so that training, the PD bar,
    evals and tracking of one run all fly the same ones."""

    car: str
    vehicle_toml: str
    modes_toml: str
    scenarios_toml: str
    reward_toml: str
    controllers_toml: str
    pieces_json: str
    # Built into the Rust module; kept to say what a run was trained with.
    approach_toml: str
    urdf: str

    @classmethod
    def read(cls, car: str = DEFAULT_CAR) -> "SimInputs":
        """The files of the repo's `configs/` and the URDF of `car` (`CARS`)."""
        if not CONFIGS_DIR.is_dir():
            raise FileNotFoundError(
                f"configs folder not found at {CONFIGS_DIR}: install ninelives from the repo "
                "checkout with `pip install -e python` so it can find configs/*.toml"
            )
        files = car_files(car)
        return cls(
            car=car,
            vehicle_toml=files.vehicle.read_text(),
            modes_toml=files.modes.read_text(),
            scenarios_toml=scenarios_text(True),
            reward_toml=(CONFIGS_DIR / "reward.toml").read_text(),
            controllers_toml=(CONFIGS_DIR / "controllers.toml").read_text(),
            pieces_json=(CONFIGS_DIR / "pieces.json").read_text(),
            approach_toml=(CONFIGS_DIR / "approach.toml").read_text(),
            urdf=files.urdf.read_text(),
        )


def load_sim_config(
    mode: str = "realistic",
    stage: str = "A",
    randomize: bool = False,
    reward_overrides: dict[str, float] | None = None,
    residual: dict[str, object] | None = None,
    randomize_mode: bool = True,
    controller: str | None = None,
    randomize_share: float = 1.0,
    widened: bool = True,
    change: dict[str, float] | None = None,
    car: str = DEFAULT_CAR,
    inputs: SimInputs | None = None,
) -> str:
    """The sim config JSON for `mode` ("realistic" or "arcade") and `stage`; `randomize`
    turns on SPEC §9.8 domain randomization for BatchedSim episodes (training only);
    `reward_overrides` replaces `[weights]` values of reward.toml (e.g. for an ablation;
    `shape.<name>` names a `[shape]` value);
    `residual` (`{"base": "pd", "scale": …}`) makes BatchedSim add the action to PD's
    throttles (`ResidualSettings.as_sim_json`); `randomize_mode=False` keeps `mode`'s
    preset under randomization, for a policy trained for one mode; `controller="hybrid"`
    trains under the game's Hybrid gate (PD flies until the gate hands over);
    `randomize_share` randomizes only that share of episodes (the rest run plain);
    `widened=False` turns scenarios.toml's `[widening]` off: the Stage A and F draws every
    result before the widening was made with; `change` (e.g. `{"mass_factor": 1.2}`, MuJoCo
    eval only, not with `randomize`) makes one fixed change to the plain car: see
    `nl_sim::randomization::CarChange`. `car` picks the vehicle and modes configs
    (`CARS`); `inputs` (a training setup's texts) is used instead of the files."""
    inputs = inputs or SimInputs.read(car)
    config = {
        "vehicle_toml": inputs.vehicle_toml,
        "modes_toml": inputs.modes_toml,
        "scenarios_toml": inputs.scenarios_toml
        if widened
        else scenarios_text(False, inputs.scenarios_toml),
        "reward_toml": override_reward_weights(inputs.reward_toml, reward_overrides or {}),
        "controllers_toml": inputs.controllers_toml,
        "pieces_json": inputs.pieces_json,
        "mode": mode,
        "stage": stage,
        "randomize": randomize,
        "randomize_mode": randomize_mode,
        "randomize_share": randomize_share,
    }
    if residual is not None:
        config["residual"] = residual
    if controller is not None:
        config["controller"] = controller
    if change is not None:
        config["change"] = change
    return json.dumps(config)


def scenarios_text(widened: bool, text: str | None = None) -> str:
    """scenarios.toml's text (`text`, else the file's), with `[widening]` switched off
    unless `widened`."""
    text = (CONFIGS_DIR / "scenarios.toml").read_text() if text is None else text
    if widened:
        return text
    head, separator, rest = text.partition("[widening]")
    rest, count = re.subn(r"^enabled\s*=\s*true", "enabled = false", rest, count=1, flags=re.M)
    if not separator or count != 1:
        raise ValueError("scenarios.toml has no [widening] enabled = true to switch off")
    return head + separator + rest


def override_reward_weights(reward_toml: str, overrides: dict[str, float]) -> str:
    """reward.toml's text with each entry named in `overrides` set to the new value.
    A plain name is a `[weights]` entry; `shape.<name>` is a `[shape]` entry. Rust still
    checks every value; a name that isn't in its table is an error."""
    for name, value in overrides.items():
        section, _, key = name.rpartition(".")
        section = section or "weights"
        try:
            reward_toml = set_toml_value(reward_toml, f"{section}.{key}", value)
        except ValueError as error:
            raise ValueError(
                f"reward_overrides: `{key}` is not a [{section}] entry of reward.toml"
            ) from error
    return reward_toml
