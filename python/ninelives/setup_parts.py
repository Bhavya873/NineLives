"""The one table of training settings: which part of a setup holds each value, whether it
belongs to the world or to learning, and whether a setup made of parts may change it.

A setting is world when it changes what an eval episode is (the car, the physics, the
start ranges, the success rules, the stage list, PD's gains) and learning when it only
changes training (PPO, the reward, the curriculum, the random draws, the noise).

A setting's name is `<part>.<key>`. The key of a TOML value is its place in the file, so
no value is listed here: they are read from the files (docs/training-setup.md).
"""

import tomllib
from dataclasses import dataclass
from typing import Any

from ninelives.sim_config import SimInputs
from ninelives.toml_edit import toml_leaves
from ninelives.train_config import ALL_STAGE_NAMES

PARTS = (
    "car",
    "air",
    "tyres",
    "sensors",
    "random_car",
    "wind",
    "obstacles",
    "stages",
    "controller",
    "observation",
    "reward",
    "ppo",
    "run",
)
# The preset every part has: change nothing. It has no file.
NO_CHANGE = "current"

WORLD = True
LEARNING = False

# Sources that are TOML texts, by the field of `SimInputs` holding each.
TOML_SOURCES = {
    "vehicle": "vehicle_toml",
    "modes": "modes_toml",
    "scenarios": "scenarios_toml",
    "reward": "reward_toml",
    "controllers": "controllers_toml",
    "approach": "approach_toml",
    "obstacles": "obstacles_toml",
}
# Which source covers each field of the sim config JSON (`sim_config.load_sim_config`):
# a source above, or the training setting of that name ("train").
SIM_JSON_FIELDS = {
    "vehicle_toml": "vehicle",
    "modes_toml": "modes",
    "scenarios_toml": "scenarios",
    "reward_toml": "reward",
    "controllers_toml": "controllers",
    "pieces_json": "pieces",
    "obstacles_toml": "obstacles",
    "car": "car",
    "mode": "train",
    "stage": "train",
    "randomize": "train",
    "randomize_mode": "train",
    "randomize_share": "train",
    "residual": "train",
    "controller": "train",
    "change": "sim",
}

IN_URDF = "it is part of the car's URDF (ninelives.car_urdf), which training does not rebuild"
COMPILED_IN = "it is compiled into the simulator"
NOT_IN_MUJOCO = "MuJoCo does not use it"
NO_BOOST = "no driver presses Boost in training"
MEASURED = "it is nitrogen's measured states, cited in configs/pressure_air.toml"
IN_CATALOGUE = "it describes the catalogue itself; edit configs/obstacles.toml"


@dataclass(frozen=True)
class Rule:
    """Puts a source's value, and everything under it, in a part. A `*` in `path` stands
    for any one name."""

    part: str
    source: str
    path: str
    world: bool
    refused: str | None = None
    # The part's name for `path`; None keeps it.
    key: str | None = None

    def rest_of(self, path: str) -> list[str] | None:
        """What `path` adds below this rule's path, or None if the rule does not cover it."""
        mine = self.path.split(".") if self.path else []
        theirs = path.split(".")
        if len(theirs) < len(mine):
            return None
        if any(a not in ("*", b) for a, b in zip(mine, theirs, strict=False)):
            return None
        return theirs[len(mine) :]

    def name_of(self, path: str) -> str:
        """The setting name of `path`, which this rule covers."""
        if self.key is None:
            return f"{self.part}.{path}"
        rest = self.rest_of(path) or []
        return ".".join(part for part in (self.part, self.key, *rest) if part)


def rules(
    part: str, source: str, world: bool, *paths: str, refused: str | None = None
) -> list[Rule]:
    return [Rule(part, source, path, world, refused) for path in paths]


def train_rule(
    part: str, path: str, world: bool, key: str | None = None, refused: str | None = None
) -> Rule:
    return Rule(part, "train", path, world, refused, key)


TRAIN_RULES = [
    train_rule("air", "mode", WORLD),
    train_rule("air", "randomize_mode", LEARNING),
    train_rule("random_car", "randomize", LEARNING),
    train_rule("random_car", "randomize_share", LEARNING),
    train_rule("stages", "stages", WORLD, key="list"),
    *[
        train_rule(
            "stages",
            f"curriculum.stage_weights.{stage}",
            LEARNING,
            key=f"weights.{stage}",
        )
        for stage in ALL_STAGE_NAMES
    ],
    train_rule("stages", "curriculum.window", LEARNING),
    train_rule("stages", "curriculum.advance_at", LEARNING),
    train_rule("stages", "curriculum.unlock.beat_pd", LEARNING),
    train_rule("stages", "curriculum.unlock.every_steps", LEARNING),
    train_rule("stages", "curriculum.promote_on", LEARNING),
    train_rule("stages", "curriculum.start_at_hardest", LEARNING),
    train_rule("controller", "controller", WORLD, key="kind"),
    train_rule("controller", "residual", WORLD, refused="MuJoCo has no residual control yet"),
    train_rule("observation", "normalize.clip_obs", LEARNING, key="clip_obs"),
    train_rule("reward", "survival_bonus", LEARNING),
    train_rule(
        "reward",
        "reward_overrides",
        LEARNING,
        key="overrides",
        refused="a setup with parts writes rewards as reward.weights.<name> or reward.shape.<name>",
    ),
    train_rule("ppo", "ppo", LEARNING, key=""),
    train_rule("run", "seed", LEARNING),
    train_rule("run", "total_steps", LEARNING),
    train_rule("run", "max_fault_share", LEARNING),
    train_rule("run", "checkpoint", LEARNING),
    train_rule("run", "simulator", WORLD, refused="a setup with parts always runs on MuJoCo"),
    train_rule("run", "play_moments", LEARNING, refused="MuJoCo has no play moments yet"),
]

VEHICLE_RULES = [
    *rules(
        "car",
        "vehicle",
        WORLD,
        "chassis.dry_mass_kg",
        "chassis.inertia_kg_m2",
        "chassis.half_extents_m",
        "chassis.roof_half_extents_m",
        "chassis.underside_chamfer_m",
        "wheels.mount_points_m",
        "wheels.radius_m",
        "wheels.suspension_rest_length_m",
        "wheels.suspension_max_travel_m",
        "wheels.max_suspension_force_n",
        "wheels.friction_slip",
        "drive.boost_max_speed_m_s",
        "steering.max_angle_low_speed_rad",
        "steering.max_rate_rad_s",
        "thrusters.nozzles.*.name",
        "thrusters.nozzles.*.position_m",
        "thrusters.nozzles.*.direction",
        refused=IN_URDF,
    ),
    *rules(
        "car",
        "vehicle",
        WORLD,
        "chassis.ccd_enabled",
        "chassis.center_of_mass_offset_m",
        "wheels.side_friction_stiffness",
        "events.respawn_delay_s",
        refused=NOT_IN_MUJOCO,
    ),
    *rules("car", "vehicle", WORLD, "chaos"),
    *rules("car", "vehicle", WORLD, "drive.boost_fade_m_s", refused=NO_BOOST),
    *rules(
        "car",
        "vehicle",
        WORLD,
        "air_drag",
        "wheels.suspension_stiffness_per_kg",
        "wheels.suspension_compression_damping_per_kg",
        "wheels.suspension_relaxation_damping_per_kg",
        "wheels.bump_stop_start_m",
        "wheels.bump_stop_rate_per_kg",
        "drive.max_engine_force_per_wheel_n",
        "drive.max_engine_power_w",
        "drive.max_speed_m_s",
        "drive.max_reverse_speed_m_s",
        "drive.brake_impulse_per_wheel_n_s",
        "drive.rolling_resistance_impulse_per_wheel_n_s",
        "drive.reverse_below_speed_m_s",
        "steering.max_angle_high_speed_rad",
        "steering.high_speed_m_s",
        "thrusters.valve_time_constant_s",
        "thrusters.exhaust_speed_m_s",
        "thrusters.interlock",
        "thrusters.nozzles.*.max_force_n",
        "events.upset_airborne_s",
        "events.upset_tilt_deg",
        "events.save_tilt_deg",
        "events.save_max_spin_rad_s",
        "events.save_hold_s",
        "events.crash_impact_speed_m_s",
        "events.upside_down_tilt_deg",
        "events.stuck_tilt_deg",
        "events.stuck_s",
        "events.out_of_bounds_y_m",
        "events.hard_landing_compression",
        "events.hard_landing_window_s",
        "events.speed_kept_delay_s",
        "events.speed_kept_min_take_off_m_s",
        "passenger",
    ),
]

MODE_NAMES = ("realistic", "arcade")
MODE_RULES = [
    *[
        rule
        for mode in MODE_NAMES
        for rule in rules(
            "air",
            "modes",
            WORLD,
            f"{mode}.thrust_scale",
            f"{mode}.unlimited_air",
            f"{mode}.tank_capacity_kg",
            f"{mode}.refill_kg_s",
            f"{mode}.refill_min_wheels",
            f"{mode}.refill_delay_s",
            f"{mode}.empty_fade_fraction",
        )
    ],
    *[
        rule
        for mode in MODE_NAMES
        for rule in rules(
            "air",
            "modes",
            WORLD,
            f"{mode}.hop_ff",
            f"{mode}.hop_s",
            f"{mode}.hop_cooldown_s",
            f"{mode}.hop_min_air_kg",
        )
    ],
    *[
        rule
        for mode in MODE_NAMES
        for rule in rules("air", "modes", WORLD, f"{mode}.boost_ff", refused=NO_BOOST)
    ],
]

SCENARIO_RULES = [
    *rules(
        "air",
        "scenarios",
        LEARNING,
        "randomization.thrust_scale",
        "randomization.unlimited_air_probability",
        "randomization.tank_capacity_kg",
    ),
    Rule(
        "air",
        "scenarios",
        "randomization.vary_mode",
        LEARNING,
        "set air.randomize_mode instead, which replaces it",
    ),
    *rules(
        "tyres",
        "scenarios",
        LEARNING,
        "randomization.tyre_grip_factor",
        "randomization.vary.tyre_grip",
    ),
    *rules(
        "sensors",
        "scenarios",
        LEARNING,
        "randomization.noise",
        "randomization.vary.sensor_noise",
    ),
    *rules(
        "random_car",
        "scenarios",
        LEARNING,
        "randomization.mass_factor",
        "randomization.center_of_mass_offset_m",
        "randomization.inertia_factor",
        "randomization.max_force_factor",
        "randomization.valve_time_constant_s",
        "randomization.latency_control_steps",
        "randomization.ground_friction",
        "randomization.stuck_nozzle_probability",
        "randomization.vary.mass",
        "randomization.vary.center_of_mass",
        "randomization.vary.inertia",
        "randomization.vary.nozzle_force",
        "randomization.vary.valve_lag",
        "randomization.vary.control_delay",
        "randomization.vary.ground_friction",
        "randomization.vary.stuck_nozzle",
    ),
    *rules("wind", "scenarios", LEARNING, "randomization.wind_strength"),
    *rules("wind", "scenarios", WORLD, "wind.storm"),
    # Wind and shoves on every stage, in training and evals alike.
    *rules("wind", "scenarios", WORLD, "outside_forces"),
    # Read only by play moments, which MuJoCo training refuses.
    *rules(
        "wind",
        "scenarios",
        WORLD,
        "wind.off",
        "wind.breeze",
        refused="training draws its wind from wind.wind.storm only",
    ),
    *rules(
        "obstacles",
        "scenarios",
        WORLD,
        "stage_f.strength",
        "stage_f.plate_ahead_m",
        "stage_f.half_width_m",
        "stage_f.run_out_m",
        "widening.stage_f.strength",
        "widening.stage_f.mixed_probability",
        "widening.stage_f.mixed_roll_share",
        "widening.stage_f.mixed_pitch_share",
    ),
    *rules(
        "stages",
        "scenarios",
        WORLD,
        "episode",
        "stage_a",
        "stage_b",
        "stage_d",
        "stage_f.time_limit_s",
        "stage_f.speed_m_s",
        "widening.enabled",
        "widening.stage_a",
        "widening.stage_f.start_tilt_deg",
        "widening.stage_f.start_yaw_deg",
        "widening.stage_f.start_spin_rad_s",
        "driver_bot.target_speed_m_s",
        "driver_bot.lookahead_base_m",
        "driver_bot.lookahead_per_speed_s",
        "driver_bot.max_turn_accel_m_s2",
        "driver_bot.speed_gain_per_m_s",
        "driver_bot.steer_noise_sigma",
        "driver_bot.steer_noise_return_per_s",
        "driver_bot.jerk_chance_per_s",
        "driver_bot.jerk_size",
        "driver_bot.jerk_s",
    ),
    *rules("stages", "scenarios", LEARNING, "curriculum_a"),
    *rules("stages", "scenarios", WORLD, "stage_c", "stage_e"),
    *rules(
        "stages",
        "scenarios",
        WORLD,
        "driver_bot.hop_timing_noise_s",
        "driver_bot.hop_clearance_m",
    ),
]

# The second air model's table, which the modes text holds only when `air.model` chooses it.
PRESSURE_AIR_RULES = [
    *rules(
        "air",
        "modes",
        WORLD,
        "pressure_air.tank_volume_m3",
        "pressure_air.tank_fill_kg",
        "pressure_air.tank_centre_m",
        "pressure_air.regulator_pressure_pa",
        "pressure_air.nozzle_exit_pressure_pa",
        "pressure_air.heat_capacity_ratio",
        "pressure_air.nitrogen_gas_constant_j_per_kg_k",
        "pressure_air.sea_level_pressure_pa",
        "pressure_air.sea_level_temperature_k",
        "pressure_air.lapse_rate_k_per_m",
        "pressure_air.troposphere_top_m",
        "pressure_air.air_gas_constant_j_per_kg_k",
        "pressure_air.standard_gravity_m_s2",
    ),
    *rules("air", "modes", WORLD, "pressure_air.curve", refused=MEASURED),
]

# configs/obstacles.toml: a setup switches obstacles, variations and conditions, weighs
# them and sets the difficulty. The rest is shown.
OBSTACLE_RULES = [
    *rules(
        "obstacles",
        "obstacles",
        WORLD,
        "generator.difficulty",
        "*.enabled",
        "*.chance",
        "*.variations.*.enabled",
        "*.variations.*.chance",
        "conditions.*.enabled",
        "conditions.*.chance",
    ),
    *rules(
        "obstacles",
        "obstacles",
        WORLD,
        "version",
        "generator.start_height_m",
        "generator.run_up_m",
        "generator.half_width_m",
        "generator.speed_m_s",
        "generator.min_time_limit_s",
        "*.name",
        "*.text",
        "*.card",
        "*.top_speed_m_s",
        "*.top_speed_provisional",
        "*.top_speed_source",
        "*.run_out_m",
        "*.sizes",
        "*.variations.*.name",
        "*.variations.*.pieces",
        "conditions.*.name",
        "conditions.*.text",
        "conditions.*.sizes",
        refused=IN_CATALOGUE,
    ),
]

OTHER_RULES = [
    Rule("air", "air", "model", WORLD),
    Rule("car", "car", "name", WORLD),
    Rule("car", "sim", "change", WORLD, "only an eval changes the car this way"),
    *rules("reward", "reward", LEARNING, "weights", "shape"),
    *rules("controller", "controllers", WORLD, "pd", "allocation"),
    *rules(
        "controller",
        "controllers",
        WORLD,
        "stunt",
        "hybrid",
        refused="no stunt or Hybrid gate flies in MuJoCo training or evals",
    ),
    Rule("obstacles", "pieces", "pieces_json", WORLD, COMPILED_IN),
    Rule("obstacles", "approach", "", WORLD, COMPILED_IN, key="approach"),
]

RULES = [
    *TRAIN_RULES,
    *VEHICLE_RULES,
    *MODE_RULES,
    *PRESSURE_AIR_RULES,
    *SCENARIO_RULES,
    *OBSTACLE_RULES,
    *OTHER_RULES,
]


@dataclass(frozen=True)
class Setting:
    """One setting: its name, where its value lives and what a setup may do with it."""

    name: str
    source: str
    path: str
    world: bool
    refused: str | None


def rules_for(source: str, path: str) -> list[Rule]:
    """The rules covering a value; the table is right when there is exactly one."""
    return [rule for rule in RULES if rule.source == source and rule.rest_of(path) is not None]


def setting_of(source: str, path: str) -> Setting:
    found = rules_for(source, path)
    if len(found) != 1:
        raise ValueError(
            f"{source} value {path!r} belongs to {len(found)} parts: fix setup_parts.py"
        )
    rule = found[0]
    return Setting(rule.name_of(path), source, path, rule.world, rule.refused)


def source_values(train: dict[str, Any], inputs: SimInputs) -> dict[tuple[str, str], Any]:
    """Every value of a setup by (source, path): the training settings and each value of
    the simulator's texts."""
    values: dict[tuple[str, str], Any] = {("train", path): value for path, value in train.items()}
    # A stage without a weight can be given one (a preset that adds Stage F must).
    for stage in ALL_STAGE_NAMES:
        values.setdefault(("train", f"curriculum.stage_weights.{stage}"), None)
    for source, field_name in TOML_SOURCES.items():
        parsed = tomllib.loads(getattr(inputs, field_name))
        values.update({(source, path): value for path, value in toml_leaves(parsed).items()})
    values["car", "name"] = inputs.car
    values["air", "model"] = inputs.air
    values["pieces", "pieces_json"] = inputs.pieces_json
    values["sim", "change"] = None
    return values


def catalog(train: dict[str, Any], inputs: SimInputs) -> dict[str, tuple[Setting, Any]]:
    """Every setting and its value by name."""
    found = {}
    for (source, path), value in source_values(train, inputs).items():
        setting = setting_of(source, path)
        found[setting.name] = (setting, value)
    return found


def shown_values(train: dict[str, Any], inputs: SimInputs) -> dict[str, tuple[Setting, Any]]:
    """`catalog` without what says nothing: stages without a weight, the empty reward
    overrides (old files' overrides are already in the reward text they are given with)
    and the eval-only car change."""
    return {
        name: (setting, value)
        for name, (setting, value) in catalog(train, inputs).items()
        if not (value is None and setting.path.startswith("curriculum.stage_weights."))
        and setting.path not in ("reward_overrides", "pieces_json", "change")
    }
