"""assets/car/car.urdf, loaded in MuJoCo, matches configs/vehicle.toml.

Expected values are read from the TOML here, and the repo → URDF frame mapping is written
out again, so a mistake in the generator's own reading or mapping shows up."""

import tomllib
from pathlib import Path
from xml.etree import ElementTree

import mujoco
import numpy as np
import pytest
from PIL import Image

from ninelives import car_picture, car_urdf
from ninelives.car_config import load_car_model, load_vehicle
from ninelives_sim import nozzle_names

VEHICLE = tomllib.loads(car_urdf.VEHICLE_PATH.read_text())
NOZZLES = VEHICLE["thrusters"]["nozzles"]
WHEELS = ("fl", "fr", "rl", "rr")
JOINT = mujoco.mjtJoint


def urdf_frame(vector):
    """Repo (+Y up, +Z right) to URDF (+Z up, +Y left)."""
    x, y, z = vector
    return np.array([x, -z, y])


def pose(model, **joints):
    """The model's positions and frames with the named joints at the given values."""
    data = mujoco.MjData(model)
    for name, value in joints.items():
        data.qpos[model.joint(name).qposadr[0]] = value
    mujoco.mj_forward(model, data)
    return data


def mass_properties(model, data):
    """Total mass, centre of mass and the inertia tensor about it, over every body."""
    masses = model.body_mass
    total = masses.sum()
    centre = masses @ data.xipos / total
    inertia = np.zeros((3, 3))
    for body in range(model.nbody):
        rotation = data.ximat[body].reshape(3, 3)
        offset = data.xipos[body] - centre
        inertia += rotation @ np.diag(model.body_inertia[body]) @ rotation.T
        inertia += masses[body] * (offset @ offset * np.eye(3) - np.outer(offset, offset))
    return total, centre, inertia


def assert_matches_config(model, vehicle):
    total, centre, inertia = mass_properties(model, pose(model))
    chassis = vehicle["chassis"]
    roll, yaw, pitch = chassis["inertia_kg_m2"]
    assert total == pytest.approx(chassis["dry_mass_kg"], abs=1e-4)
    np.testing.assert_allclose(centre, 0.0, atol=1e-7)
    np.testing.assert_allclose(inertia, np.diag([roll, pitch, yaw]), atol=1e-3)


@pytest.fixture(scope="module")
def model():
    return mujoco.MjModel.from_xml_path(str(car_urdf.URDF_PATH))


def test_frame_conversion_maps_up_to_z_and_right_to_minus_y():
    assert car_urdf.repo_to_urdf((1.0, 2.0, 3.0)) == (1.0, -3.0, 2.0)
    assert str(car_urdf.repo_to_urdf((-1.0, 0.0, 0.0))[1]) == "0.0"


def test_committed_urdf_is_what_the_generator_makes():
    assert car_urdf.URDF_PATH.read_text() == car_urdf.generate(), (
        "assets/car/car.urdf is stale: run `python -m ninelives.car_urdf`"
    )


def test_main_writes_the_urdf_into_a_new_folder(tmp_path):
    out = tmp_path / "car" / "car.urdf"
    car_urdf.main(["--out", str(out)])
    assert out.read_bytes() == car_urdf.URDF_PATH.read_bytes()


def test_mass_centre_of_mass_and_inertia_equal_the_config(model):
    assert_matches_config(model, VEHICLE)


def test_links_are_the_chassis_the_wheel_chains_and_the_nozzles_in_order(model):
    names = [model.body(i).name for i in range(1, model.nbody)]
    chains = [f"suspension_{w}" for w in WHEELS] + [f"wheel_{w}" for w in WHEELS]
    chains += ["knuckle_fl", "knuckle_fr"]
    configured = [nozzle["name"] for nozzle in NOZZLES]
    assert configured == nozzle_names()
    assert names[0] == "chassis"
    assert sorted(names[1:-10]) == sorted(chains)
    assert names[-10:] == configured


@pytest.mark.parametrize("wheel", WHEELS)
def test_each_wheel_hangs_from_its_own_suspension_and_steering(model, wheel):
    front = wheel in ("fl", "fr")
    chain = [f"wheel_{wheel}", f"suspension_{wheel}", "chassis"]
    if front:
        chain.insert(1, f"knuckle_{wheel}")
    body = model.body(chain[0]).id
    for parent in chain[1:]:
        body = model.body_parentid[body]
        assert model.body(body).name == parent

    travel = VEHICLE["wheels"]["suspension_max_travel_m"]
    suspension = model.joint(f"suspension_{wheel}")
    assert suspension.type[0] == JOINT.mjJNT_SLIDE
    np.testing.assert_array_equal(suspension.axis, [0, 0, 1])
    np.testing.assert_allclose(suspension.range, [0, travel])
    spin = model.joint(f"spin_{wheel}")
    assert spin.type[0] == JOINT.mjJNT_HINGE
    assert not spin.limited[0]
    np.testing.assert_array_equal(spin.axis, [0, 1, 0])
    if not front:
        return
    angle = VEHICLE["steering"]["max_angle_low_speed_rad"]
    steering = model.joint(f"steering_{wheel}")
    assert steering.type[0] == JOINT.mjJNT_HINGE
    np.testing.assert_array_equal(steering.axis, [0, 0, 1])
    np.testing.assert_allclose(steering.range, [-angle, angle])


def test_only_the_front_wheels_steer(model):
    joints = {model.joint(i).name for i in range(model.njnt)}
    assert {j for j in joints if j.startswith("steering")} == {"steering_fl", "steering_fr"}
    assert model.njnt == 4 + 4 + 2


def test_positive_joint_values_compress_steer_left_and_roll_forward(model):
    data = pose(model, suspension_fl=0.1, steering_fl=0.3, spin_rl=0.2)
    rest = pose(model)
    wheel = model.body("wheel_fl").id
    assert data.xpos[wheel][2] - rest.xpos[wheel][2] == pytest.approx(0.1)
    nose = data.body("knuckle_fl").xmat.reshape(3, 3)[:, 0]
    assert nose[1] == pytest.approx(np.sin(0.3))
    top_of_wheel = data.body("wheel_rl").xmat.reshape(3, 3)[:, 2]
    assert top_of_wheel[0] == pytest.approx(np.sin(0.2))


@pytest.mark.parametrize(("index", "wheel"), list(enumerate(WHEELS)))
def test_wheels_sit_a_rest_length_below_their_mounts(model, index, wheel):
    mount = VEHICLE["wheels"]["mount_points_m"][index]
    rest = VEHICLE["wheels"]["suspension_rest_length_m"]
    expected = urdf_frame(mount) - [0, 0, rest]
    np.testing.assert_allclose(pose(model).body(f"wheel_{wheel}").xpos, expected, atol=1e-8)


@pytest.mark.parametrize("nozzle", NOZZLES, ids=lambda n: n["name"])
def test_each_nozzle_frame_is_placed_and_points_along_its_push(model, nozzle):
    frame = pose(model).body(nozzle["name"])
    np.testing.assert_allclose(frame.xpos, urdf_frame(nozzle["position_m"]), atol=1e-8)
    push = frame.xmat.reshape(3, 3)[:, 0]
    np.testing.assert_allclose(push, urdf_frame(nozzle["direction"]), atol=1e-8)


def test_visual_and_collision_shapes_are_kept_apart(model):
    collision = model.geom_contype == 1
    assert set(model.geom_group[collision]) == {0}
    assert set(model.geom_group[~collision]) == {1}
    # Body (two boxes around the chamfer), roof and four wheels.
    assert collision.sum() == 3 + 4
    assert (~collision).sum() > collision.sum()


def test_chassis_collision_boxes_cover_the_config_body_and_clear_the_chamfer(model):
    chassis = model.body("chassis").id
    ours = (model.geom_bodyid == chassis) & (model.geom_contype == 1)
    boxes = sorted(
        zip(model.geom_pos[ours].tolist(), model.geom_size[ours].tolist(), strict=True),
        key=lambda box: box[0][2],
    )
    half_x, half_y, half_z = VEHICLE["chassis"]["half_extents_m"]
    length, rise = VEHICLE["chassis"]["underside_chamfer_m"]
    roof_x, roof_y, roof_z = VEHICLE["chassis"]["roof_half_extents_m"]
    expected = [
        ([0, 0, -half_y + rise / 2], [half_x - length, half_z, rise / 2]),
        ([0, 0, rise / 2], [half_x, half_z, half_y - rise / 2]),
        ([0, 0, half_y + roof_y], [roof_x, roof_z, roof_y]),
    ]
    np.testing.assert_allclose(boxes, expected, atol=1e-8)


def box_points(model, data, geom, per_edge=21):
    """A grid through a box geom, corners included, in the world frame."""
    steps = np.linspace(-1.0, 1.0, per_edge)
    grid = np.stack(np.meshgrid(steps, steps, steps), axis=-1).reshape(-1, 3)
    rotation = data.geom_xmat[geom].reshape(3, 3)
    return data.geom_xpos[geom] + (grid * model.geom_size[geom]) @ rotation.T


def test_the_body_the_eye_sees_stays_inside_the_collision_boxes(model):
    """So nothing drawn passes through a surface the chamfered body clears."""
    data = pose(model)
    ours = model.geom_bodyid == model.body("chassis").id
    collision = np.flatnonzero(ours & (model.geom_contype == 1))
    for geom in np.flatnonzero(ours & (model.geom_contype == 0)):
        points = box_points(model, data, geom)
        inside = np.zeros(len(points), dtype=bool)
        for box in collision:
            offset = (points - data.geom_xpos[box]) @ data.geom_xmat[box].reshape(3, 3)
            inside |= np.all(np.abs(offset) <= model.geom_size[box] + 1e-6, axis=1)
        assert inside.all(), (
            f"visual box at {model.geom_pos[geom]} (half sizes {model.geom_size[geom]}) "
            f"sticks out at {points[~inside][0]}"
        )


@pytest.mark.parametrize("wheel", WHEELS)
def test_joint_effort_and_speed_limits_come_from_the_config(wheel):
    """MuJoCo does not keep a URDF's velocity limits, so read the file itself."""
    robot = ElementTree.parse(car_urdf.URDF_PATH).getroot()

    def limit(joint, key):
        return float(robot.find(f"joint[@name='{joint}']/limit").get(key))

    wheels = VEHICLE["wheels"]
    force_n = wheels["max_suspension_force_n"]
    assert limit(f"suspension_{wheel}", "effort") == force_n
    assert limit(f"suspension_{wheel}", "velocity") == VEHICLE["drive"]["boost_max_speed_m_s"]
    if wheel not in ("fl", "fr"):
        return
    torque_n_m = wheels["friction_slip"] * force_n * wheels["radius_m"]
    assert limit(f"steering_{wheel}", "effort") == pytest.approx(torque_n_m)
    assert limit(f"steering_{wheel}", "velocity") == VEHICLE["steering"]["max_rate_rad_s"]


def edited(tmp_path: Path, source: Path, old: str, new: str) -> Path:
    """A copy of `source` with the first `old` replaced by `new`."""
    text = source.read_text()
    assert old in text, f"{source.name} no longer contains {old!r}"
    copy = tmp_path / source.name
    copy.write_text(text.replace(old, new, 1))
    return copy


def test_a_lopsided_car_still_matches_the_config(tmp_path):
    """Off-centre wheels give products of inertia, which the chassis must cancel."""
    path = edited(tmp_path, car_urdf.VEHICLE_PATH, "[1.3, 0.0, -0.85]", "[1.5, 0.1, -0.9]")
    lopsided = mujoco.MjModel.from_xml_string(car_urdf.generate(vehicle_path=path))
    assert_matches_config(lopsided, tomllib.loads(path.read_text()))


def test_a_body_without_a_chamfer_is_one_collision_box(tmp_path):
    path = edited(tmp_path, car_urdf.VEHICLE_PATH, "[0.6, 0.3]", "[0.0, 0.3]")
    plain = mujoco.MjModel.from_xml_string(car_urdf.generate(vehicle_path=path))
    assert (plain.geom_contype == 1).sum() == 2 + 4


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("dry_mass_kg = 1800.0", "", "chassis.dry_mass_kg is missing"),
        ("dry_mass_kg = 1800.0", 'dry_mass_kg = "heavy"', "dry_mass_kg must be a number"),
        ("dry_mass_kg = 1800.0", "dry_mass_kg = inf", "dry_mass_kg must be finite"),
        ("radius_m = 0.34", "radius_m = -0.34", "wheels.radius_m must be positive"),
        ("[2.1, 0.45, 1.0]", "[2.1, 0.45]", "half_extents_m must list 3 numbers"),
        ("[2.1, 0.45, 1.0]", "[2.1, 0.0, 1.0]", "half_extents_m must all be positive"),
        ("[0.6, 0.3]", "[2.5, 0.3]", "underside_chamfer_m length"),
        ("[0.6, 0.3]", "[0.6, 0.9]", "underside_chamfer_m rise"),
        ("[1.3, 0.0, -0.85]", "[1.3, 0.0, 0.85]", "not on the FL corner"),
        ("    [-1.3, 0.0, 0.85],\n", "", "must list 4 points"),
        ('name = "B_R"', 'name = "B_L"', "name of nozzle 9 must be a unique name"),
        ('[[thrusters.nozzles]]\nname = "B_R"', "[spare]", "nozzles must list 10 entries"),
        ("direction = [0.0, 1.0, 0.0]", "direction = [0.0, 2.0, 0.0]", "L_FL must have length 1"),
        (
            "position_m = [1.6, -0.3, 0.85]",
            "position_m = [1.6, -0.3]",
            r"thrusters.nozzles\[1\].position_m must list 3 numbers",
        ),
        (
            "[chassis]\n",
            "[chassis]\ncenter_of_mass_offset_m = [0.0, 0.1, 0.0]\n",
            "center_of_mass_offset_m must be zero",
        ),
        ("[chassis]", "[chassis", "not valid TOML"),
    ],
)
def test_a_bad_vehicle_config_is_refused_with_the_field(tmp_path, old, new, message):
    path = edited(tmp_path, car_urdf.VEHICLE_PATH, old, new)
    with pytest.raises(ValueError, match=message) as error:
        load_vehicle(path)
    assert str(path) in str(error.value)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("mass_kg = 24.7", "mass_kg = 0", "wheel.mass_kg must be positive"),
        ("[hub]", "[hubs]", "hub is missing"),
    ],
)
def test_a_bad_car_model_is_refused_with_the_field(tmp_path, old, new, message):
    path = edited(tmp_path, car_urdf.CAR_MODEL_PATH, old, new)
    with pytest.raises(ValueError, match=message):
        load_car_model(path)


@pytest.mark.parametrize(
    ("wheel_mass", "message"), [("500", "outweigh"), ("300", "impossible inertia")]
)
def test_wheels_too_heavy_for_the_config_are_refused(tmp_path, wheel_mass, message):
    path = edited(tmp_path, car_urdf.CAR_MODEL_PATH, "24.7", wheel_mass)
    with pytest.raises(ValueError, match=message):
        car_urdf.generate(model_path=path)


def test_a_rim_as_big_as_the_tyre_is_refused(tmp_path):
    path = edited(tmp_path, car_urdf.CAR_MODEL_PATH, "0.23", "0.34")
    with pytest.raises(ValueError, match="rim_radius_m must be smaller"):
        car_urdf.generate(model_path=path)


def test_the_picture_scene_shows_only_the_visual_shapes():
    scene = car_picture.load_scene(car_urdf.URDF_PATH)
    assert scene.vis.global_.offwidth == car_picture.WIDTH_PX
    assert scene.vis.global_.offheight == car_picture.HEIGHT_PX
    assert scene.nlight == 1
    assert list(car_picture.visual_only().geomgroup[:2]) == [0, 1]


def test_the_picture_of_a_missing_urdf_says_how_to_make_it(tmp_path, capsys):
    with pytest.raises(SystemExit):
        car_picture.main(["--urdf", str(tmp_path / "none.urdf")])
    assert "python -m ninelives.car_urdf" in capsys.readouterr().err


def test_the_picture_is_saved_into_a_new_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(car_picture, "render", lambda _: Image.new("RGB", (2, 2)))
    out = tmp_path / "images" / "car.png"
    car_picture.main(["--out", str(out)])
    assert out.is_file()
