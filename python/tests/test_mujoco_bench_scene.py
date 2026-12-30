"""The browser bench's committed scene is what the generator writes today, with the
config's springs. Skipped without the C++ module (CONTRIBUTING.md)."""

import tomllib
from pathlib import Path

import mujoco
import numpy as np
import pytest

pytest.importorskip("ninelives_mujoco", reason="cpp/ is not built")

from ninelives.car_urdf import VEHICLE_PATH  # noqa: E402
from ninelives.mujoco_bench_scene import SCENE_PATH, main  # noqa: E402

COMPILED = (
    "body_mass",
    "body_inertia",
    "body_pos",
    "geom_size",
    "geom_pos",
    "geom_friction",
    "jnt_range",
    "actuator_biasprm",
    "actuator_forcerange",
    "key_qpos",
    "key_qvel",
)


def load(path: Path) -> mujoco.MjModel:
    return mujoco.MjModel.from_xml_string(path.read_text(encoding="utf-8"))


def test_the_committed_scene_is_up_to_date(tmp_path: Path) -> None:
    main(["--out", str(tmp_path / "scene.xml")])

    fresh, committed = load(tmp_path / "scene.xml"), load(SCENE_PATH)

    assert committed.opt.timestep == pytest.approx(fresh.opt.timestep)
    for name in COMPILED:
        np.testing.assert_allclose(
            getattr(committed, name),
            getattr(fresh, name),
            rtol=1e-4,
            atol=1e-4,
            err_msg=f"{name}: run `python -m ninelives.mujoco_bench_scene`",
        )


def test_the_springs_are_the_configs() -> None:
    vehicle = tomllib.loads(VEHICLE_PATH.read_text(encoding="utf-8"))
    mass_kg = vehicle["chassis"]["dry_mass_kg"]
    wheels = vehicle["wheels"]

    bias = load(SCENE_PATH).actuator("suspension_fl").biasprm

    assert bias[1] == -wheels["suspension_stiffness_per_kg"] * mass_kg
    assert bias[2] == -wheels["suspension_compression_damping_per_kg"] * mass_kg
