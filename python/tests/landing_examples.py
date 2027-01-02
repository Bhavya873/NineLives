"""Makes docs/landing-examples.md and its pictures: the clean landing limits with their
sources, and for each staged ending its verdicts, measures, the reason and a picture of its
start, touch and end.

    python python/tests/landing_examples.py

Needs the C++ build (CONTRIBUTING.md) and, for the pictures, OpenGL.
"""

import json
import tomllib
from dataclasses import dataclass
from typing import Any

import mujoco
from PIL import Image, ImageDraw, ImageFont
from staged_endings import ENDINGS, Ending
from staged_flights import STEPS_PER_S, Flight, fly, time_limit_s, verdict

from ninelives.clean_landing import (
    CLEAN_LANDING_PATH,
    Limits,
    broken_limits,
    is_clean,
    load_limits,
)
from ninelives.measure_clean_landings import RESULT_PATH
from ninelives.mujoco_drop import new_simulator, render
from ninelives.sim_config import REPO_ROOT

PAGE_PATH = REPO_ROOT / "docs" / "landing-examples.md"
PICTURES = "images/landing-examples"
PANEL_PX = (400, 225)
LIMIT_NAMES = {
    "hard_landing": "hard landing",
    "heading_error": "heading error",
    "body_touch": "body or roof touched",
    "spin": "spin at touchdown",
    "settle_time": "settle time",
}
NOT_LANDED = {
    "hard_impact": "crashed, hitting too hard",
    "upside_down": "crashed, its roof touching while upside down",
    "stuck": "crashed, stuck tipped over for too long",
    "timed_out": "the time ran out",
    "bad_landing": "landed too far off its heading",
}
JOINTS = ("suspension_fl", "suspension_fr", "suspension_rl", "suspension_rr")

INTRO = """# Clean landing examples

A **clean landing** is a run that landed (SPEC §9.5) and also kept every limit below
([TECHNICAL.md §8](TECHNICAL.md)). The 24 endings are the ones the landing rule is tested
with (`python/tests/staged_endings.py`). An ending is either flown on the car in MuJoCo or
made by hand: states the rules are fed directly, which no physics flew and which need not
be possible. A picture shows only where the car is, so the speeds and body contacts a
hand-made ending tells the rules of cannot be seen in it.

Each picture shows the start, the touch and the end. The touch is the first contact after
the car was in the air.

This page is made by `python python/tests/landing_examples.py`; do not edit it.
"""


@dataclass(frozen=True)
class Example:
    ending: Ending
    flight: Flight


def limits_section(limits: Limits) -> str:
    """The limits as a table, with where each comes from."""
    config = tomllib.loads(CLEAN_LANDING_PATH.read_text())

    def source(name: str) -> str:
        table = config[name]
        parts = []
        if "source" in table:
            parts.append(f"`{table['source']['file']}` `{table['source']['key']}`")
        if "proposed" in table:
            parts.append(f"**Proposed.** {table['proposed']}")
        return ". ".join(parts)

    rows = [
        (
            "Hard landing",
            f"no wheel's suspension reaches {limits.hard_landing_compression:g} compression",
            source("hard_landings"),
        ),
        (
            "Heading error",
            f"up to {limits.heading_error_deg:g}°; none to judge passes",
            source("heading_error"),
        ),
        ("Body or roof", "touches nothing", "No number: any touch counts"),
        (
            "Spin at touchdown",
            f"up to {limits.spin_rad_s:g} rad/s; no flight passes",
            source("spin"),
        ),
        (
            "Settle time",
            f"up to {limits.settle_after_landing_s:g} s; never settled fails",
            source("settle_time"),
        ),
    ]
    lines = ["## Limits", "", "| Limit | A clean landing has | Source |", "|---|---|---|"]
    lines += [f"| {name} | {has} | {where} |" for name, has, where in rows]
    return "\n".join([*lines, "", settle_note()]) + "\n"


def settle_note() -> str:
    """What the settle time limit rejects on each stage, from the saved scores."""
    result = json.loads(RESULT_PATH.read_text())
    rejected = " and ".join(
        f"{pd['rejected_landings']['settle_time']} of PD's {pd['landings']['count']} landings "
        f"on Stage {stage}"
        for stage, pd in ((stage, both["pd"]) for stage, both in result["stages"].items())
    )
    return (
        "Settle time here counts from the landing, or from the first contact in a run with no "
        "flight, so the drop a driven car starts with, its drive and its jump are left out. "
        f"The limit rejects {rejected} "
        "([results/clean_landings.json](../results/clean_landings.json))."
    )


def touch_step(flight: Flight) -> int | None:
    """The first step that touches after one that did not; None without such a step."""
    touching = [
        bool(flight.field("wheel_contact")[step].any()) or len(flight.touching_contacts(step)) > 0
        for step in range(len(flight.rows))
    ]
    return next(
        (step for step in range(1, len(touching)) if touching[step] and not touching[step - 1]),
        None,
    )


def no_touch_note(flight: Flight) -> str:
    on_ground = flight.field("wheel_contact")[0].any() or len(flight.touching_contacts(0))
    return "starts on the ground" if on_ground else "never touches"


def verdict_lines(example: Example, limits: Limits) -> list[str]:
    """The two verdicts and the reason: what the code says of this run."""
    result = example.flight.result
    landing = verdict(result, time_limit_s(example.ending.stage))
    clean = is_clean(result, limits)
    broken = broken_limits(result, limits)
    if broken is None:
        raise ValueError(f"{example.ending.name} lacks a measure")
    if not result["success"]:
        reason = f"it did not land: {NOT_LANDED[landing]}"
    elif broken:
        reason = "it breaks: " + ", ".join(LIMIT_NAMES[name] for name in broken)
    else:
        reason = "it landed and keeps every limit"
    return [
        f"- Landing verdict: {'landed' if result['success'] else 'not landed'} (`{landing}`)",
        f"- Clean landing: {'yes' if clean else 'no'}",
        f"- Why: {reason}",
    ]


def _measure(value: float | None, unit: str, missing: str) -> str:
    return missing if value is None else f"{value:.2f}{unit}"


def measures_line(result: dict[str, Any]) -> str:
    return (
        f"- Measures: hard landings {result['hard_landings']}; "
        f"heading error {_measure(result['landing_heading_error_deg'], '°', 'none')}; "
        f"body or roof touched {'yes' if result['body_touched'] else 'no'}; "
        f"spin at touchdown {_measure(result['touchdown_spin_rad_s'], ' rad/s', 'no flight')}; "
        "settle time from the landing "
        f"{_measure(result['settle_after_landing_s'], ' s', 'never settled')}"
    )


def ending_section(example: Example, limits: Limits) -> str:
    ending, flight = example.ending, example.flight
    flown = "flown on the car in MuJoCo" if ending.source == "physics" else "**hand-made states**"
    touch = "" if touch_step(flight) is not None else f" The car {no_touch_note(flight)}."
    lines = [
        f"### {ending.title}",
        "",
        f"`{ending.name}`, Stage {ending.stage}, {flown}.{touch}",
        "",
        f"![{ending.title}: start, touch and end]({PICTURES}/{ending.name}.png)",
        "",
        *verdict_lines(example, limits),
        measures_line(flight.result),
    ]
    return "\n".join(lines) + "\n"


def page(examples: list[Example], limits: Limits) -> str:
    sections = [INTRO, limits_section(limits), "## Endings\n"]
    sections += [ending_section(example, limits) for example in examples]
    return "\n".join(sections)


def examples() -> list[Example]:
    return [Example(ending, fly(ending)) for ending in ENDINGS]


def poses(flight: Flight, steps: list[int]) -> tuple[str, list[list[float]]]:
    """The MuJoCo scene and, for each step, the car's joint positions at it."""
    simulator = new_simulator()
    scene_xml = simulator.scene_xml()
    model = mujoco.MjModel.from_xml_string(scene_xml)
    frames = []
    for step in steps:
        simulator.place(
            flight.field("position_m")[step].tolist(), flight.field("rotation_xyzw")[step].tolist()
        )
        qpos = simulator.qpos()
        # Without the springs' travel a parked car's wheels would sink into the floor.
        for joint, travel_m in zip(JOINTS, flight.field("suspension_m")[step], strict=True):
            qpos[int(model.joint(joint).qposadr[0])] = float(travel_m)
        frames.append(qpos)
    return scene_xml, frames


def picture(example: Example) -> Image.Image:
    """The start, touch and end side by side; a blank panel says why it has no touch."""
    flight = example.flight
    touch = touch_step(flight)
    steps = {"start": 0, "touch": touch, "end": len(flight.rows) - 1}
    scene_xml, frames = poses(flight, [step for step in steps.values() if step is not None])
    rendered = iter(render(scene_xml, frames))
    sheet = Image.new("RGB", (len(steps) * PANEL_PX[0], PANEL_PX[1]), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=18)
    for column, (label, step) in enumerate(steps.items()):
        left = column * PANEL_PX[0]
        if step is None:
            label = f"{label}: {no_touch_note(flight)}"
        else:
            full = next(rendered)
            # The middle three quarters, where the camera holds the car.
            width, height = full.size
            middle = full.crop((width // 8, height // 8, width * 7 // 8, height * 7 // 8))
            sheet.paste(middle.resize(PANEL_PX), (left, 0))
            label = f"{label} ({(step + 1) / STEPS_PER_S:.2f} s)"
        draw.text((left + 8, 6), label, fill="black", font=font)
        draw.line([(left, 0), (left, PANEL_PX[1])], fill="white", width=3)
    return sheet


def main() -> None:
    limits = load_limits()
    flown = examples()
    folder = PAGE_PATH.parent / PICTURES
    folder.mkdir(parents=True, exist_ok=True)
    for example in flown:
        picture(example).save(folder / f"{example.ending.name}.png", optimize=True)
    PAGE_PATH.write_text(page(flown, limits))


if __name__ == "__main__":
    main()
