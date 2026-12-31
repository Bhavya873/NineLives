"""A recorded run's messages as rows of the `samples` table (docs/run-analysis.md). Values
are stored at the step they were recorded in; nothing is shifted, scaled or filled in.
"""

from typing import Any

from ninelives.replay_recording import Run

# The topics with exactly one message per step. `/car/events` has one per event.
STEP_TOPICS = (
    "/tf",
    "/car/velocity",
    "/car/thrusters",
    "/car/tank",
    "/car/wheels",
    "/car/contacts",
    "/car/sensors",
    "/car/controller",
)


def axes(name: str, unit: str, vector: Any, letters: str = "xyz") -> dict[str, float]:  # noqa: ANN401
    """A protobuf vector or quaternion as one column per axis."""
    suffix = f"_{unit}" if unit else ""
    return {f"{name}_{axis}{suffix}": getattr(vector, axis) for axis in letters}


def messages_by_step(run: Run) -> tuple[dict[str, list[Any]], dict[int, list[str]]]:
    """Each per-step topic's messages in step order, and each step's events. Refuses a run
    in which a topic lacks a step."""
    topics: dict[str, list[Any]] = {topic: [] for topic in STEP_TOPICS}
    events: dict[int, list[str]] = {}
    for message in run.messages:
        if message.topic == "/car/events":
            events.setdefault(message.step, []).append(message.decoded.json)
        elif message.topic in topics:
            if message.step != len(topics[message.topic]) + 1:
                raise ValueError(f"{message.topic} skips or repeats step {message.step}")
            topics[message.topic].append(message.decoded)
    if len({len(messages) for messages in topics.values()}) != 1:
        raise ValueError("the topics hold different numbers of steps")
    return topics, events


def contact_row(contact: Any) -> dict[str, float]:  # noqa: ANN401 - a protobuf message
    return {
        "part": contact.part,
        **axes("position", "m", contact.position_m),
        **axes("force", "n", contact.force_n),
        "distance_m": contact.distance_m,
    }


def step_row(step: tuple[Any, ...]) -> dict[str, Any]:
    """One step's messages, in the order of `STEP_TOPICS`, as columns."""
    transform, velocity, thrusters, tank, wheels, contacts, sensors, controller = step
    stamp = transform.timestamp
    return {
        "time_ns": stamp.seconds * 1_000_000_000 + stamp.nanos,
        **axes("position", "m", transform.translation),
        **axes("rotation", "", transform.rotation, "xyzw"),
        **axes("linear_velocity", "m_s", velocity.linear_m_s),
        **axes("angular_velocity", "rad_s", velocity.angular_rad_s),
        "commanded": list(thrusters.commanded),
        "valve_command": list(thrusters.valve_command),
        "valve_opening": list(thrusters.valve_opening),
        "thrust_n": list(thrusters.thrust_n),
        "air_kg": tank.air_kg,
        "air_used_kg": tank.air_used_kg,
        "tank_idle_s": tank.idle_s,
        "thrust_gate": tank.thrust_gate,
        "wheel_contact": [wheel.contact for wheel in wheels.wheels],
        "suspension_m": [wheel.suspension_m for wheel in wheels.wheels],
        "suspension_m_s": [wheel.suspension_m_s for wheel in wheels.wheels],
        "wheel_spin_rad_s": [wheel.spin_rad_s for wheel in wheels.wheels],
        "steering_angle_rad": wheels.steering_angle_rad,
        "contacts": [contact_row(contact) for contact in contacts.contacts],
        **axes("accelerometer", "m_s2", sensors.accelerometer_m_s2),
        **axes("gyro", "rad_s", sensors.gyro_rad_s),
        **axes("orientation", "", sensors.orientation, "xyzw"),
        "ai_in_control": controller.ai_in_control,
        "policy_out_of_envelope": controller.policy_out_of_envelope,
        "has_allocation": controller.has_allocation,
        "requested_wrench": list(controller.requested_wrench),
        "predicted_wrench": list(controller.predicted_wrench),
        "saturated": list(controller.saturated),
        "iterations": controller.iterations,
        "thrusters_locked": controller.thrusters_locked,
    }


def sample_rows(run: Run, batch_id: str, seed: int) -> list[dict[str, Any]]:
    """Every step of `run` as a `samples` row."""
    topics, events = messages_by_step(run)
    return [
        {
            "batch_id": batch_id,
            "seed": seed,
            "step": number,
            **step_row(step),
            "events": events.get(number, []),
        }
        for number, step in enumerate(zip(*topics.values(), strict=True), start=1)
    ]
