"""The drop demo: PD lands the car in MuJoCo, and the frames become a video. Skipped
without the C++ module (CONTRIBUTING.md); drawing needs OpenGL, so it is not tested."""

from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("ninelives_mujoco", reason="cpp/ is not built")

from ninelives.mujoco_drop import Drop, fly, save_video  # noqa: E402


def test_pd_recovers_the_tilted_drop_onto_four_wheels() -> None:
    drop = Drop()
    sim, frames = fly(drop)

    state = sim.car_state()
    assert state.wheel_contact == [True] * 4
    assert -state.gravity_dir_body[1] > 0.99
    assert sum(value**2 for value in state.linear_velocity_body_m_s) < 0.05**2
    assert sim.air_used_kg > 0
    assert len(frames) == 30 * drop.duration_s + 1


def test_an_impossible_drop_is_refused() -> None:
    with pytest.raises(ValueError, match="above zero"):
        fly(Drop(height_m=-1))


@pytest.mark.parametrize("field", ["height_m", "roll_deg", "pitch_deg", "duration_s"])
@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_a_drop_that_is_not_finite_is_refused(field: str, value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        fly(Drop(**{field: value}))


def test_the_video_keeps_every_frame(tmp_path: Path) -> None:
    pictures = [Image.new("RGB", (8, 8), colour) for colour in ("red", "green", "blue")]

    save_video(pictures, tmp_path / "out" / "drop.webp")

    with Image.open(tmp_path / "out" / "drop.webp") as video:
        assert video.n_frames == 3


def test_only_webp_videos_are_written(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="webp"):
        save_video([Image.new("RGB", (8, 8))], tmp_path / "drop.mp4")
