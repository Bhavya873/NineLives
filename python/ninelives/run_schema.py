"""The columns of the `runs` and `samples` tables, the only place they are listed
(docs/run-analysis.md). The types are written as AWS Glue writes them; the Parquet schemas
are built from them, and a Glue table definition is compared with them.
"""

import pyarrow as pa

# The parts of one ground contact, in `samples.contacts`.
CONTACT_FIELDS = (
    ("part", "int"),
    ("position_x_m", "double"),
    ("position_y_m", "double"),
    ("position_z_m", "double"),
    ("force_x_n", "double"),
    ("force_y_n", "double"),
    ("force_z_n", "double"),
    ("distance_m", "double"),
)
CONTACT_TYPE = f"array<struct<{','.join(f'{name}:{kind}' for name, kind in CONTACT_FIELDS)}>>"


def columns(kind: str, *names: str) -> tuple[tuple[str, str], ...]:
    """Columns of one Glue type."""
    return tuple((name, kind) for name in names)


def vector(name: str, unit: str, axes: str = "xyz") -> tuple[tuple[str, str], ...]:
    """One double column per axis, such as `position_x_m`."""
    suffix = f"_{unit}" if unit else ""
    return columns("double", *(f"{name}_{axis}{suffix}" for axis in axes))


# A run's columns that an eval report gives by the same name, in every episode's row.
RESULT_COLUMNS = (
    *columns("boolean", "success"),
    *columns("string", "crash_cause", "preset", "spin_axis"),
    *columns("bigint", "saves", "hard_landings"),
    *columns(
        "double",
        "strength",
        "duration_s",
        # The landing speed. Null for a run that never landed.
        "touchdown_fall_m_s",
        "touchdown_spin_rad_s",
        "landing_heading_error_deg",
        "peak_tilt_deg",
        "settle_time_s",
        "speed_kept",
        "air_left_kg",
        "air_used_kg",
        "air_used_in_saves_kg",
    ),
)
# What the clean landing score (`ninelives.clean_landing`) added: from the report's row,
# whether the body or roof touched and the settle time from the landing, and whether the run
# is a clean landing. Null for a report made without those measures.
LANDING_COLUMNS = (
    *columns("boolean", "body_touched", "clean_landing"),
    *columns("double", "settle_after_landing_s"),
)
# And those its header gives, the same for every run of the eval.
HEADER_COLUMNS = (
    # A report names its car only when it is not the default.
    *columns("string", "controller", "stage", "mode", "car"),
    *columns("boolean", "randomized", "widened"),
    *columns(
        "string",
        # Null without a policy (PD, Off).
        "policy_hash",
        "git_sha",
        "mujoco_version",
        "physics_hash",
        "car_model_hash",
        "controller_config_hash",
    ),
)

# Settings of the header that older reports, or stages without them, do not give.
OPTIONAL_HEADER_COLUMNS = (
    *columns("boolean", "randomize_mode"),
    # Stage G's obstacle settings.
    *columns("string", "obstacles_hash"),
)

# What a report's `run_facts` say of each run; null for a report made without them. The
# `situation_` columns are `ninelives_sim.situation_names()`, null where one cannot apply.
FACT_COLUMNS = (
    # Counted from 1; null for a run that never landed.
    *columns("bigint", "landing_step"),
    *columns("double", "closing_speed_m_s"),
    *columns(
        "boolean",
        "situation_nozzle_at_limit",
        "situation_low_air_in_flight",
        "situation_two_wheels_first",
        "situation_tilt_past_150",
        "situation_stuck_lift_nozzle",
        "situation_ai_pd_switch_in_spin",
        "situation_shove_before_landing",
        "situation_take_off_before_landing",
    ),
)
# Measured from a recording (`ninelives.run_measures`), so null for a run that was not
# recorded, and where the measure does not apply.
MEASURE_COLUMNS = (
    *columns(
        "double",
        "heading_error_at_landing_deg",
        "time_to_upright_s",
        "lowest_air_share_in_flight",
    ),
    # One value per nozzle; null for a nozzle the car does not have.
    *columns("array<double>", "share_at_limit"),
    *columns("bigint", "ai_pd_switches"),
    *columns("double", "hardest_contact_force_n", "braking_spare_m"),
    *columns("array<string>", "dead_nozzles"),
)

# The physics fingerprint's hash and the platform it was flown on; "no fingerprint" for a
# report made without one. Compare hashes of one platform and MuJoCo version only.
FINGERPRINT_COLUMNS = columns("string", "physics_fingerprint", "physics_fingerprint_platform")

RUN_COLUMNS = (
    *columns("string", "batch_id"),
    *columns("bigint", "seed"),
    *HEADER_COLUMNS,
    *OPTIONAL_HEADER_COLUMNS,
    *FINGERPRINT_COLUMNS,
    # The report's `scenarios_hash`; without one, from a recording's metadata, so null for a
    # run that was not recorded.
    *columns("string", "generator_config_hash"),
    *RESULT_COLUMNS,
    *LANDING_COLUMNS,
    *FACT_COLUMNS,
    *MEASURE_COLUMNS,
    # True if the result is from before the landing-speed fix; null if that is unknown.
    *columns("boolean", "before_landing_fix"),
    # From the storage root; null for a run that was not recorded.
    *columns("string", "mcap_path", "mcap_sha256"),
)

SAMPLE_COLUMNS = (
    *columns("string", "batch_id"),
    *columns("bigint", "seed"),
    # Counted from 1; `time_ns` is the step's end in simulated time.
    *columns("bigint", "step", "time_ns"),
    *vector("position", "m"),
    *vector("rotation", "", "xyzw"),
    *vector("linear_velocity", "m_s"),
    *vector("angular_velocity", "rad_s"),
    # One value per nozzle, in the order of docs/recording.md.
    *columns("array<float>", "commanded", "valve_command", "valve_opening"),
    *columns("array<double>", "thrust_n"),
    *columns("float", "air_kg", "air_used_kg", "tank_idle_s", "thrust_gate"),
    # One value per wheel: FL, FR, RL, RR.
    *columns("array<boolean>", "wheel_contact"),
    *columns("array<double>", "suspension_m", "suspension_m_s", "wheel_spin_rad_s"),
    *columns("float", "steering_angle_rad"),
    *columns(CONTACT_TYPE, "contacts"),
    *vector("accelerometer", "m_s2"),
    *vector("gyro", "rad_s"),
    *vector("orientation", "", "xyzw"),
    *columns("boolean", "ai_in_control", "policy_out_of_envelope", "has_allocation"),
    # Empty without an allocation.
    *columns("array<float>", "requested_wrench", "predicted_wrench"),
    *columns("array<boolean>", "saturated"),
    *columns("bigint", "iterations"),
    *columns("boolean", "thrusters_locked"),
    # The rules' events of this step, as JSON.
    *columns("array<string>", "events"),
)

TABLES = {"runs": RUN_COLUMNS, "samples": SAMPLE_COLUMNS}

SCALARS = {
    "boolean": pa.bool_(),
    "int": pa.int32(),
    "bigint": pa.int64(),
    "float": pa.float32(),
    "double": pa.float64(),
    "string": pa.string(),
}


def arrow_type(glue_type: str) -> pa.DataType:
    """The Parquet type of a column whose Glue type is `glue_type`."""
    if glue_type == CONTACT_TYPE:
        return pa.list_(pa.struct([(name, SCALARS[kind]) for name, kind in CONTACT_FIELDS]))
    if glue_type.startswith("array<"):
        return pa.list_(SCALARS[glue_type.removeprefix("array<").removesuffix(">")])
    return SCALARS[glue_type]


def arrow_schema(table: str) -> pa.Schema:
    return pa.schema([(name, arrow_type(kind)) for name, kind in TABLES[table]])


def glue_differences(definition: dict[str, list[dict[str, str]]]) -> list[str]:
    """How a Glue definition, `{table: [{"Name": ..., "Type": ...}]}`, differs from the
    tables here; empty if it matches, in column order too."""
    differences = [
        f"table {name} is in only one of them" for name in sorted(set(TABLES) ^ set(definition))
    ]
    for table in sorted(set(TABLES) & set(definition)):
        ours = list(TABLES[table])
        theirs = [(column["Name"], column["Type"]) for column in definition[table]]
        if ours == theirs:
            continue
        only = sorted(set(ours) ^ set(theirs))
        differences.append(f"{table}: {only if only else 'the columns are in another order'}")
    return differences
