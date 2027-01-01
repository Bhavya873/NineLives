"""Builds the JSON that configures `ninelives_sim.BatchedSim`.

The Rust module never reads files: this reads the repo's `configs/*.toml` and
`configs/pieces.json` and passes their text, plus the mode and stage to run (see
crates/nl-py/src/config.rs).
"""

import json
import re
import tomllib
from dataclasses import asdict, dataclass, replace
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
    # The second air model's table, for a car it is set up for.
    pressure_air: Path | None = None


# How the air behaves (docs/reported-car.md): weightless and steady until the tank is nearly
# empty, or a tank with weight, pressure and temperature under a thinning atmosphere
# (configs/pressure_air.toml).
AIR_MODELS = ("constant", "pressure")
DEFAULT_AIR = "constant"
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
        CONFIGS_DIR / "pressure_air.toml",
    ),
}


def car_files(car: str) -> CarFiles:
    """The files of the car named `car`."""
    if car not in CARS:
        raise ValueError(f"car must be one of {tuple(CARS)}, not {car!r}")
    return CARS[car]


@dataclass(frozen=True)
class OutsideForces:
    """scenarios.toml's `[outside_forces]`: wind and shoves on MuJoCo cars, in training and
    evals. `strength` 0 is none; 1 is the storm wind and shoves of the `[chaos]` sizes."""

    strength: float = 0.0
    wind: bool = True
    shoves: bool = True

    def __post_init__(self) -> None:
        number = isinstance(self.strength, (int, float)) and not isinstance(self.strength, bool)
        if not (number and 0.0 <= self.strength <= 1.0):
            raise ValueError(f"outside forces strength must be from 0 to 1, not {self.strength!r}")
        for name in ("wind", "shoves"):
            value = getattr(self, name)
            if not isinstance(value, bool):
                raise ValueError(f"outside forces {name} must be true or false, not {value!r}")

    @classmethod
    def of(cls, scenarios_toml: str) -> "OutsideForces":
        """The setting in a scenarios.toml's text; none if the text has no such table."""
        table = tomllib.loads(scenarios_toml).get("outside_forces", {})
        return cls(**{name: table[name] for name in asdict(cls()) if name in table})

    def write(self, scenarios_toml: str) -> str:
        """`scenarios_toml` with its `[outside_forces]` set to this."""
        values = asdict(replace(self, strength=float(self.strength)))
        for name, value in values.items():
            scenarios_toml = set_toml_value(scenarios_toml, f"outside_forces.{name}", value)
        return scenarios_toml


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
    # configs/obstacles.toml, stage G's catalogue. Empty in settings saved before stage G,
    # which never run it.
    obstacles_toml: str = ""

    @property
    def air(self) -> str:
        """The air model the modes text chooses (`AIR_MODELS`)."""
        return "pressure" if "pressure_air" in tomllib.loads(self.modes_toml) else DEFAULT_AIR

    @classmethod
    def read(cls, car: str = DEFAULT_CAR, air: str = DEFAULT_AIR) -> "SimInputs":
        """The files of the repo's `configs/` and the URDF of `car` (`CARS`), with the
        random tank range in the car's own size. The `air` model "pressure" adds its table
        to the modes text."""
        if not CONFIGS_DIR.is_dir():
            raise FileNotFoundError(
                f"configs folder not found at {CONFIGS_DIR}: install ninelives from the repo "
                "checkout with `pip install -e python` so it can find configs/*.toml"
            )
        files = car_files(car)
        if air not in AIR_MODELS:
            raise ValueError(f"air must be one of {AIR_MODELS}, not {air!r}")
        modes_toml = files.modes.read_text()
        if air != DEFAULT_AIR:
            if files.pressure_air is None:
                raise ValueError(f"air {air!r} is not set up for car {car!r}")
            modes_toml = f"{modes_toml}\n{files.pressure_air.read_text()}"
        scenarios_toml = scenarios_text(True)
        if car != DEFAULT_CAR:
            scenarios_toml = scaled_tank_range(scenarios_toml, modes_toml)
        return cls(
            car=car,
            vehicle_toml=files.vehicle.read_text(),
            modes_toml=modes_toml,
            scenarios_toml=scenarios_toml,
            reward_toml=(CONFIGS_DIR / "reward.toml").read_text(),
            controllers_toml=(CONFIGS_DIR / "controllers.toml").read_text(),
            pieces_json=(CONFIGS_DIR / "pieces.json").read_text(),
            approach_toml=(CONFIGS_DIR / "approach.toml").read_text(),
            urdf=files.urdf.read_text(),
            obstacles_toml=(CONFIGS_DIR / "obstacles.toml").read_text(),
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
    change: dict[str, float] | dict[str, str] | None = None,
    car: str = DEFAULT_CAR,
    inputs: SimInputs | None = None,
    outside_forces: OutsideForces | None = None,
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
    `nl_rules::randomization::CarChange`. `car` picks the vehicle and modes configs
    (`CARS`); `inputs` (a training setup's texts) is used instead of the files;
    `outside_forces` (MuJoCo only) replaces the scenarios text's `[outside_forces]`."""
    inputs = inputs or SimInputs.read(car)
    scenarios_toml = (
        inputs.scenarios_toml if widened else scenarios_text(False, inputs.scenarios_toml)
    )
    if outside_forces is not None:
        scenarios_toml = outside_forces.write(scenarios_toml)
    config = {
        "vehicle_toml": inputs.vehicle_toml,
        "modes_toml": inputs.modes_toml,
        "scenarios_toml": scenarios_toml,
        "reward_toml": override_reward_weights(inputs.reward_toml, reward_overrides or {}),
        "controllers_toml": inputs.controllers_toml,
        "pieces_json": inputs.pieces_json,
        "car": inputs.car,
        "mode": mode,
        "stage": stage,
        "randomize": randomize,
        "randomize_mode": randomize_mode,
        "randomize_share": randomize_share,
    }
    if inputs.obstacles_toml:
        config["obstacles_toml"] = inputs.obstacles_toml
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


def scaled_tank_range(scenarios_toml: str, modes_toml: str) -> str:
    """`scenarios_toml` with the random tank range, which is sized for the current car,
    scaled to the car of `modes_toml`: each end stays the same share of the car's own
    Realistic tank."""
    current_toml = CARS[DEFAULT_CAR].modes.read_text()
    share = _tank_kg(modes_toml) / _tank_kg(current_toml)
    drawn_kg = tomllib.loads(scenarios_toml)["randomization"]["tank_capacity_kg"]
    scaled_kg = [end_kg * share for end_kg in drawn_kg]
    return set_toml_value(scenarios_toml, "randomization.tank_capacity_kg", scaled_kg)


def _tank_kg(modes_toml: str) -> float:
    return tomllib.loads(modes_toml)["realistic"]["tank_capacity_kg"]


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
