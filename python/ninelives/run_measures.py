"""What one recorded run shows about how it went, from its `samples` rows
(docs/run-analysis.md defines each measure). A measure is None where it was not measured.

Step n's contacts and wheel contact describe its start, so the car's state as step n began
is the pose and velocity of row n - 1.
"""

import math
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ninelives.sim_config import CONFIGS_DIR, SimInputs
from ninelives_sim import (
    nozzle_names,
    physics_dt_s,
    physics_hash,
    throttle_at_limit,
    touch_distance_m,
)

GRAVITY_M_S2 = 9.81
NOZZLES = tuple(nozzle_names())
LIFT_NOZZLES = tuple(name for name in NOZZLES if name.startswith("L_"))
# The recording's `CarPart` numbers of the body and the roof; the rest are tyres.
CHASSIS_PARTS = (0, 1)
# A valve opened this far should be pushing.
OPEN_VALVE = 0.5

Sample = Mapping[str, Any]


@dataclass(frozen=True)
class CarFacts:
    """What the measures need to know about the car a run flew."""

    # None with unlimited air.
    tank_capacity_kg: float | None
    # By nozzle, True where the plain car has one that can push.
    has_nozzle: tuple[bool, ...]
    # Upward acceleration with every lift nozzle open, less gravity.
    braking_m_s2: float
    upset_tilt_deg: float
    save_tilt_deg: float
    # The closing speed the car survives.
    safe_speed_m_s: float


def car_facts(inputs: SimInputs, mode: str, drawn: Mapping[str, Any] | None = None) -> CarFacts:
    """The facts of the car of `inputs` in `mode`; `drawn` is what a randomized run's
    recording says it drew."""
    vehicle = tomllib.loads(inputs.vehicle_toml)
    preset = tomllib.loads(inputs.modes_toml)[mode]
    nozzles = {nozzle["name"]: nozzle for nozzle in vehicle["thrusters"]["nozzles"]}
    plain_force_n = {name: nozzles[name]["max_force_n"] for name in NOZZLES}
    car = {
        "mass_kg": vehicle["chassis"]["dry_mass_kg"],
        "max_force_n": plain_force_n,
        "thrust_scale": preset["thrust_scale"],
        "unlimited_air": preset["unlimited_air"],
        "tank_capacity_kg": preset["tank_capacity_kg"],
        **(drawn or {}),
    }
    lift_n = sum(car["max_force_n"][name] for name in LIFT_NOZZLES) * car["thrust_scale"]
    events = vehicle["events"]
    return CarFacts(
        tank_capacity_kg=None if car["unlimited_air"] else car["tank_capacity_kg"],
        has_nozzle=tuple(plain_force_n[name] > 0 for name in NOZZLES),
        braking_m_s2=lift_n / car["mass_kg"] - GRAVITY_M_S2,
        upset_tilt_deg=events["upset_tilt_deg"],
        save_tilt_deg=events["save_tilt_deg"],
        safe_speed_m_s=events["crash_impact_speed_m_s"],
    )


def flown_inputs(
    car: str, physics: str, approach: Path = CONFIGS_DIR / "approach.toml"
) -> SimInputs | None:
    """The car's files, if they are still the ones a report with `physics_hash` `physics`
    flew; else None."""
    inputs = SimInputs.read(car)
    current = physics_hash(
        inputs.vehicle_toml, inputs.modes_toml, inputs.pieces_json, approach.read_text()
    )
    return inputs if current == physics else None


def touching(row: Sample) -> bool:
    """Whether a wheel, the body or the roof touched as the step began."""
    return any(row["wheel_contact"]) or any(
        contact["part"] in CHASSIS_PARTS and contact["distance_m"] <= touch_distance_m()
        for contact in row["contacts"]
    )


def flat_nose(row: Sample) -> tuple[float, float] | None:
    """The nose flattened onto the ground as a unit (x, z); None pointing straight up or
    down."""
    x, y, z, w = (row[f"rotation_{axis}"] for axis in "xyzw")
    nose_x = 1 - 2 * (y * y + z * z)
    nose_z = 2 * (x * z - w * y)
    length = math.hypot(nose_x, nose_z)
    return None if length < 1e-3 else (nose_x / length, nose_z / length)


def tilt_deg(row: Sample) -> float:
    """The angle between the car's up axis and world up."""
    up = 1 - 2 * (row["rotation_x"] ** 2 + row["rotation_z"] ** 2)
    return math.degrees(math.acos(max(-1.0, min(1.0, up))))


def heading_error_deg(samples: Sequence[Sample], landing_step: int | None) -> float | None:
    """The angle between the flat nose as the wheels last left the ground before the
    landing and on the landing step; None without such a take-off."""
    if landing_step is None:
        return None
    landing = landing_step - 1
    take_off = next(
        (
            index
            for index in range(landing - 1, 0, -1)
            if not any(samples[index]["wheel_contact"]) and any(samples[index - 1]["wheel_contact"])
        ),
        None,
    )
    if take_off is None:
        return None
    before, after = flat_nose(samples[take_off]), flat_nose(samples[landing])
    if before is None or after is None:
        return None
    dot = before[0] * after[0] + before[1] * after[1]
    cross = before[0] * after[1] - before[1] * after[0]
    return math.degrees(math.atan2(abs(cross), dot))


def time_to_upright_s(samples: Sequence[Sample], facts: CarFacts) -> float | None:
    """From the first step tilted past the upset angle to the next one under the save
    angle; None for a car that never tipped over or never got upright again."""
    tipped = None
    for index, row in enumerate(samples):
        if tipped is None and tilt_deg(row) > facts.upset_tilt_deg:
            tipped = index
        elif tipped is not None and tilt_deg(row) < facts.save_tilt_deg:
            return (index - tipped) * physics_dt_s()
    return None


def lowest_air_share(flight: Sequence[Sample], facts: CarFacts) -> float | None:
    """The least of the tank in any flight step; None with unlimited air or no flight."""
    if facts.tank_capacity_kg is None or not flight:
        return None
    return min(row["air_kg"] for row in flight) / facts.tank_capacity_kg


def share_at_limit(flight: Sequence[Sample], facts: CarFacts) -> list[float | None] | None:
    """By nozzle, the share of flight steps with its valve told to open fully; None for a
    nozzle the car does not have, and for a run with no flight."""
    if not flight:
        return None
    limit = throttle_at_limit()
    return [
        sum(row["valve_command"][nozzle] >= limit for row in flight) / len(flight)
        if present
        else None
        for nozzle, present in enumerate(facts.has_nozzle)
    ]


def switches(samples: Sequence[Sample]) -> int:
    """How often the nozzles changed hands between the AI and PD."""
    return sum(
        before["ai_in_control"] != after["ai_in_control"]
        for before, after in zip(samples, samples[1:], strict=False)
    )


def hardest_contact_force_n(samples: Sequence[Sample]) -> float | None:
    """The largest single contact force, tyres included; None for a car that never
    touched."""
    forces = [
        math.hypot(contact["force_x_n"], contact["force_y_n"], contact["force_z_n"])
        for row in samples
        for contact in row["contacts"]
    ]
    return max(forces, default=None)


def braking_spare_m(
    samples: Sequence[Sample], landing_step: int | None, facts: CarFacts
) -> float | None:
    """The least spare height on the way to the landing: the height still to fall (0 at or
    below the landing's), less the height full lift needs to slow the fall to the speed
    the car survives. Below 0, it was too late to brake. None without a landing."""
    if landing_step is None or landing_step < 2 or facts.braking_m_s2 <= 0:
        return None
    landing = landing_step - 1
    first = landing
    while first > 0 and not touching(samples[first - 1]):
        first -= 1
    # The states as each step of the last flight began, and as the landing step did.
    states = samples[max(first - 1, 0) : landing]
    ground_m = states[-1]["position_y_m"]
    return min(
        max(state["position_y_m"] - ground_m, 0.0)
        - (max(-state["linear_velocity_y_m_s"], 0.0) ** 2 - facts.safe_speed_m_s**2)
        / (2 * facts.braking_m_s2)
        for state in states
    )


def dead_nozzles(samples: Sequence[Sample], facts: CarFacts) -> list[str]:
    """The nozzles that gave no push while their valve was open and the tank had air."""
    return [
        name
        for nozzle, name in enumerate(NOZZLES)
        if facts.has_nozzle[nozzle]
        and any(
            row["valve_opening"][nozzle] > OPEN_VALVE
            and row["thrust_n"][nozzle] == 0
            and row["thrust_gate"] > 0
            and before["thrust_gate"] > 0
            for before, row in zip(samples, samples[1:], strict=False)
        )
    ]


def measure_run(
    samples: Sequence[Sample],
    facts: CarFacts | None,
    landing_step: int | None,
    hybrid: bool,
) -> dict[str, Any]:
    """Every measure of one run, by its `runs` column. `facts` is None when the car's files
    are no longer the ones flown, and `landing_step` when the run never landed or its
    report does not say; the measures that need them are then None. `hybrid` says the AI
    and PD could hand over."""
    measures: dict[str, Any] = {
        "heading_error_at_landing_deg": heading_error_deg(samples, landing_step),
        "time_to_upright_s": None,
        "lowest_air_share_in_flight": None,
        "share_at_limit": None,
        "ai_pd_switches": switches(samples) if hybrid else None,
        "hardest_contact_force_n": hardest_contact_force_n(samples),
        "braking_spare_m": None,
        "dead_nozzles": None,
    }
    if facts is None:
        return measures
    flight = [row for row in samples if not touching(row)]
    return measures | {
        "time_to_upright_s": time_to_upright_s(samples, facts),
        "lowest_air_share_in_flight": lowest_air_share(flight, facts),
        "share_at_limit": share_at_limit(flight, facts),
        "braking_spare_m": braking_spare_m(samples, landing_step, facts),
        "dead_nozzles": dead_nozzles(samples, facts),
    }
