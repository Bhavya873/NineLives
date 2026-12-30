"""The Python wrapper passes values and errors through to the C++ simulator."""

import unittest
from pathlib import Path

import ninelives_mujoco

REPO = Path(__file__).resolve().parents[2]


def texts() -> dict[str, str]:
    paths = {
        "urdf": "assets/car/car.urdf",
        "vehicle_toml": "configs/vehicle.toml",
        "modes_toml": "configs/modes.toml",
        "scenarios_toml": "configs/scenarios.toml",
    }
    return {name: (REPO / path).read_text(encoding="utf-8") for name, path in paths.items()}


class ModuleTest(unittest.TestCase):
    def test_a_step_moves_time_valves_and_air(self) -> None:
        sim = ninelives_mujoco.Simulator(**texts())
        sim.place([0.0, 20.0, 0.0])
        sim.step(throttles=[1.0] * 10)
        self.assertAlmostEqual(sim.time_s, ninelives_mujoco.PHYSICS_DT_S)
        self.assertGreater(sim.valve_openings[0], 0.0)
        self.assertLess(sim.air_kg, 260.0)
        self.assertAlmostEqual(sim.air_kg + sim.air_used_kg, 260.0, places=3)

    def test_state_is_in_repo_axes(self) -> None:
        sim = ninelives_mujoco.Simulator(**texts())
        sim.place([1.0, 5.0, 2.0], linear_velocity_m_s=[0.0, 0.0, 3.0])
        self.assertEqual(sim.pose().position_m, [1.0, 5.0, 2.0])
        state = sim.car_state()
        self.assertEqual(state.gravity_dir_body, [0.0, -1.0, 0.0])
        self.assertEqual(state.linear_velocity_body_m_s, [0.0, 0.0, 3.0])
        self.assertEqual(state.height_m, 5.0)
        self.assertEqual(len(sim.qpos()), 17)
        self.assertIn("<mujoco", sim.scene_xml())

    def test_bad_input_raises_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ninelives_mujoco.SimulationError, "turbo"):
            ninelives_mujoco.Simulator(**texts(), mode="turbo")
        sim = ninelives_mujoco.Simulator(**texts())
        with self.assertRaisesRegex(ValueError, "position_m"):
            sim.place([float("nan"), 0.0, 0.0])
        with self.assertRaises(TypeError):
            sim.step(throttles=[1.0] * 9)


if __name__ == "__main__":
    unittest.main()
