"""`ninelives_sim.PdController`: the Rust PD flying a car state handed in from outside."""

import pytest

ninelives_sim = pytest.importorskip("ninelives_sim")

from ninelives.sim_config import CONFIGS_DIR  # noqa: E402

LIFT = slice(0, 4)
FRONT_LEFT, FRONT_RIGHT, REAR_LEFT, REAR_RIGHT = range(4)


def controller(mode: str = "realistic") -> "ninelives_sim.PdController":
    texts = [(CONFIGS_DIR / name).read_text() for name in ("vehicle.toml", "modes.toml")]
    return ninelives_sim.PdController(*texts, (CONFIGS_DIR / "controllers.toml").read_text(), mode)


def throttles(
    gravity_dir_body: list[float], fall_m_s: float = 0.0, wheels_down: bool = False
) -> list[float]:
    velocity = [fall_m_s * axis for axis in gravity_dir_body]
    return controller().throttles(
        gravity_dir_body, [0.0] * 3, velocity, 3.0, [wheels_down] * 4, 1.0, 1.0
    )


def test_a_fast_level_fall_is_braked_with_the_lift_nozzles() -> None:
    assert min(throttles([0.0, -1.0, 0.0], fall_m_s=12.0)[LIFT]) > 0.1


def test_a_car_rolled_right_side_down_lifts_harder_on_the_right() -> None:
    # Rolled about +X by 0.5 rad, world-down leans towards body +Z (right).
    lift = throttles([0.0, -0.878, 0.479])
    right = lift[FRONT_RIGHT] + lift[REAR_RIGHT]
    assert right > lift[FRONT_LEFT] + lift[REAR_LEFT]


def test_a_car_on_its_wheels_is_left_alone() -> None:
    assert throttles([0.0, -1.0, 0.0], wheels_down=True) == [0.0] * 10


def test_bad_input_is_refused() -> None:
    with pytest.raises(ValueError, match="turbo"):
        controller("turbo")
    with pytest.raises(ValueError, match="finite"):
        throttles([float("nan"), -1.0, 0.0])
