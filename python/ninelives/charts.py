"""Draws the README charts (SVG, no plotting library) from the committed results.

    python -m ninelives.charts --repo . --out docs/images

Writes `results-by-stage.svg` (success rate per stage, Off / PD / Hybrid, both modes, from
`results/eval_*.json`) and `viewer-curve.svg` (the training viewer's checkpoint curve, from
`curve.json` of the newest run in `web/public/checkpoints/`).
"""

import argparse
import json
import logging
from pathlib import Path

STAGES = "ABCDE"
CONTROLLERS = [
    ("off", "Off", "#9aa5b1"),
    ("pd", "PD", "#2e86ab"),
    ("hybrid", "Hybrid (PD + AI)", "#e4572e"),
]
MODES = ["realistic", "arcade"]

log = logging.getLogger(__name__)


def success_rate(results: Path, controller: str, stage: str, mode: str) -> float | None:
    """Success rate of one eval file, or None when that controller was not run there."""
    path = results / f"eval_{controller}_{stage}_{mode}.json"
    if not path.is_file():
        return None
    return float(json.loads(path.read_text())["summary"]["success_rate"])


BAR_PANEL_WIDTH = 360
BAR_PANEL_HEIGHT = 260
BAR_TOP = 40
BAR_BOTTOM = 60
BAR_LEFT = 40


def bar_panel_parts(results: Path, mode: str, mode_index: int) -> list[str]:
    """The SVG elements of one mode's panel: title, gridlines and one bar group per stage."""
    panel_w, top, left = BAR_PANEL_WIDTH, BAR_TOP, BAR_LEFT
    plot_h = BAR_PANEL_HEIGHT - top - BAR_BOTTOM
    x0 = left + mode_index * (panel_w + 10)
    parts = [
        f'<text x="{x0}" y="22" font-weight="600">{mode.capitalize()}, 1000 episodes per bar</text>'
    ]
    for tick in (0, 0.5, 1.0):
        y = top + plot_h * (1 - tick)
        parts.append(
            f'<line x1="{x0}" x2="{x0 + panel_w - 20}" y1="{y:.1f}" y2="{y:.1f}" stroke="#ddd"/>'
        )
        if mode_index == 0:
            parts.append(
                f'<text x="{x0 - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{int(tick * 100)}%</text>'
            )
    group_w = (panel_w - 20) / len(STAGES)
    for stage_index, stage in enumerate(STAGES):
        parts.extend(bar_group_parts(results, stage, mode, x0 + stage_index * group_w, group_w))
    return parts


def bar_group_parts(
    results: Path, stage: str, mode: str, group_x: float, group_w: float
) -> list[str]:
    """The stage label and one bar per controller; a controller with no eval file gets no bar."""
    plot_h = BAR_PANEL_HEIGHT - BAR_TOP - BAR_BOTTOM
    parts = [
        f'<text x="{group_x + group_w / 2:.1f}" y="{BAR_TOP + plot_h + 16}" text-anchor="middle">Stage {stage}</text>'
    ]
    bar_w = (group_w - 8) / len(CONTROLLERS)
    for bar_index, (key, _, color) in enumerate(CONTROLLERS):
        rate = success_rate(results, key, stage, mode)
        if rate is None:
            continue
        h = plot_h * rate
        parts.append(
            f'<rect x="{group_x + 4 + bar_index * bar_w:.1f}" y="{BAR_TOP + plot_h - h:.1f}" '
            f'width="{bar_w - 1:.1f}" height="{h:.1f}" fill="{color}"/>'
        )
    return parts


def legend_parts(legend_y: float) -> list[str]:
    """One colour swatch and name per controller, in a row at `legend_y`."""
    parts = []
    for index, (_, name, color) in enumerate(CONTROLLERS):
        lx = BAR_LEFT + index * 160
        parts.append(f'<rect x="{lx}" y="{legend_y - 9}" width="10" height="10" fill="{color}"/>')
        parts.append(f'<text x="{lx + 14}" y="{legend_y}">{name}</text>')
    return parts


def by_stage_svg(results: Path) -> str:
    """Grouped bars: one panel per mode, one group per stage, one bar per controller."""
    width = 2 * BAR_PANEL_WIDTH + BAR_LEFT + 20
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {BAR_PANEL_HEIGHT + 40}" '
        'font-family="system-ui, sans-serif" font-size="11">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    for mode_index, mode in enumerate(MODES):
        parts.extend(bar_panel_parts(results, mode, mode_index))
    parts.extend(legend_parts(BAR_PANEL_HEIGHT + 20))
    parts.append("</svg>")
    return "\n".join(parts)


CURVE_PALETTE = ["#2e86ab", "#76b041", "#e4572e", "#f6ae2d", "#6f4e7c", "#555555"]
CURVE_WIDTH = 560
CURVE_HEIGHT = 280
CURVE_LEFT = 44
CURVE_TOP = 36
CURVE_BOTTOM = 44


def curve_stage_parts(curve: dict, stage: str, index: int, max_steps: int) -> list[str]:
    """One stage's success-rate line over the checkpoints, plus its label under the plot."""
    plot_w = CURVE_WIDTH - CURVE_LEFT - 20
    plot_h = CURVE_HEIGHT - CURVE_TOP - CURVE_BOTTOM
    points = [
        (
            CURVE_LEFT + plot_w * entry["steps"] / max_steps,
            CURVE_TOP + plot_h * (1 - entry["stages"][stage]["success_rate"]),
        )
        for entry in curve["checkpoints"]
        if stage in entry["stages"]
    ]
    text = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    color = CURVE_PALETTE[index % len(CURVE_PALETTE)]
    return [
        f'<polyline points="{text}" fill="none" stroke="{color}" stroke-width="1.8"/>',
        f'<text x="{CURVE_LEFT + index * 60}" y="{CURVE_HEIGHT - 10}" fill="{color}">Stage {stage}</text>',
    ]


def curve_svg(curve_json: Path) -> str:
    """Success rate against training steps for each stage, from the viewer's curve file."""
    curve = json.loads(curve_json.read_text())
    left, top = CURVE_LEFT, CURVE_TOP
    plot_w = CURVE_WIDTH - left - 20
    plot_h = CURVE_HEIGHT - top - CURVE_BOTTOM
    max_steps = max(entry["steps"] for entry in curve["checkpoints"])
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {CURVE_WIDTH} {CURVE_HEIGHT}" '
        'font-family="system-ui, sans-serif" font-size="11">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{left}" y="20" font-weight="600">{curve["title"]} ({curve["episodes"]} episodes per point)</text>',
    ]
    for tick in (0, 0.5, 1.0):
        y = top + plot_h * (1 - tick)
        parts.append(
            f'<line x1="{left}" x2="{left + plot_w}" y1="{y:.1f}" y2="{y:.1f}" stroke="#ddd"/>'
        )
        parts.append(
            f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{int(tick * 100)}%</text>'
        )
    for index, stage in enumerate(curve["stages"]):
        parts.extend(curve_stage_parts(curve, stage, index, max_steps))
    parts.append(
        f'<text x="{left + plot_w}" y="{CURVE_HEIGHT - 26}" text-anchor="end" fill="#555">'
        f"training steps (max {max_steps / 1e6:.0f}M)</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


SWEEP_LINES = [("pd", "PD", "#2e86ab"), ("ai", "AI", "#76b041"), ("hybrid", "Hybrid", "#e4572e")]
SWEEP_AXES = [
    ("delay_control_steps", "Control delay (steps of 1/60 s)"),
    ("mass_factor", "Dry mass (x plain)"),
    ("tyre_grip_factor", "Tyre grip (x plain)"),
]
SWEEP_PANEL_WIDTH = 270
SWEEP_STUCK_WIDTH = 400
SWEEP_PLOT_HEIGHT = 150
SWEEP_ROW_HEIGHT = 210
SWEEP_LEFT = 44
SWEEP_TOP = 40


def percent_grid(x0: float, width: float, y0: float, labelled: bool) -> list[str]:
    """Gridlines at 0, 50 and 100% success for a panel whose plot starts at (x0, y0)."""
    parts = []
    for tick in (0, 0.5, 1.0):
        y = y0 + SWEEP_PLOT_HEIGHT * (1 - tick)
        parts.append(f'<line x1="{x0}" x2="{x0 + width}" y1="{y:.1f}" y2="{y:.1f}" stroke="#ddd"/>')
        if labelled:
            parts.append(
                f'<text x="{x0 - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{tick:.0%}</text>'
            )
    return parts


def sweep_rates(report: dict, stage: str, controller: str, axis: str) -> dict:
    """Success rate by value; an axis' plain value comes from the plain car's point."""
    return {
        p["value"]: p["success_rate"]
        for p in report["points"]
        if (p["stage"], p["controller"], p["axis"]) == (stage, controller, axis)
    }


def sweep_line_panel(report: dict, stage: str, axis: str, x0: float, y0: float) -> list[str]:
    """One stage and axis: a line per controller, ringed where it starts to fail, and a
    dashed line at the plain car."""
    values = report["config"]["values"][axis]
    width = SWEEP_PANEL_WIDTH - 24
    plain = 0 if axis == "delay_control_steps" else 1.0

    def x_of(value: float) -> float:
        return x0 + width * (value - values[0]) / (values[-1] - values[0])

    def y_of(rate: float) -> float:
        return y0 + SWEEP_PLOT_HEIGHT * (1 - rate)

    bottom = y0 + SWEEP_PLOT_HEIGHT
    parts = [
        f'<line x1="{x_of(plain):.1f}" x2="{x_of(plain):.1f}" y1="{y0}" y2="{bottom}" '
        'stroke="#999" stroke-dasharray="3 3"/>'
    ]
    parts += [
        f'<text x="{x_of(value):.1f}" y="{bottom + 14}" text-anchor="middle" fill="#555">'
        f"{value:g}</text>"
        for value in values
    ]
    for controller, _, color in SWEEP_LINES:
        rates = sweep_rates(report, stage, controller, axis)
        rates[plain] = sweep_rates(report, stage, controller, "plain")[0]
        line = " ".join(f"{x_of(v):.1f},{y_of(rates[v]):.1f}" for v in values)
        parts.append(f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="1.8"/>')
        parts += [
            f'<circle cx="{x_of(row["fails_at"]):.1f}" cy="{y_of(rates[row["fails_at"]]):.1f}" '
            f'r="4" fill="#fff" stroke="{color}" stroke-width="1.8"/>'
            for row in report["failures"]
            if (row["stage"], row["controller"], row["axis"]) == (stage, controller, axis)
            and row["fails_at"] is not None
        ]
    return parts


def sweep_stuck_panel(report: dict, stage: str, x0: float, y0: float) -> list[str]:
    """One stage: success with each nozzle stuck, a bar per controller, and a tick at the
    plain car's success."""
    names = report["config"]["stuck_nozzles"]
    group_w = (SWEEP_STUCK_WIDTH - 20) / len(names)
    bar_w = (group_w - 6) / len(SWEEP_LINES)
    bottom = y0 + SWEEP_PLOT_HEIGHT
    parts = []
    for index, name in enumerate(names):
        group_x = x0 + index * group_w
        parts.append(
            f'<text x="{group_x + group_w / 2:.1f}" y="{bottom + 14}" text-anchor="middle" '
            f'fill="#555">{name}</text>'
        )
        for bar, (controller, _, color) in enumerate(SWEEP_LINES):
            height = (
                SWEEP_PLOT_HEIGHT * sweep_rates(report, stage, controller, "stuck_nozzle")[name]
            )
            plain = sweep_rates(report, stage, controller, "plain")[0]
            x = group_x + 3 + bar * bar_w
            y_plain = bottom - SWEEP_PLOT_HEIGHT * plain
            parts.append(
                f'<rect x="{x:.1f}" y="{bottom - height:.1f}" width="{bar_w - 1:.1f}" '
                f'height="{height:.1f}" fill="{color}"/>'
            )
            parts.append(
                f'<line x1="{x:.1f}" x2="{x + bar_w - 1:.1f}" y1="{y_plain:.1f}" '
                f'y2="{y_plain:.1f}" stroke="#222"/>'
            )
    return parts


def robustness_svg(report: dict) -> str:
    """The robustness sweep (`ninelives.robustness_sweep`): a row per stage, a panel per
    thing changed."""
    stages = report["config"]["stages"]
    width = SWEEP_LEFT + len(SWEEP_AXES) * SWEEP_PANEL_WIDTH + SWEEP_STUCK_WIDTH
    height = SWEEP_TOP + len(stages) * SWEEP_ROW_HEIGHT + 30
    episodes = report["config"]["episodes"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="11">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{SWEEP_LEFT}" y="18" font-weight="600">Success on MuJoCo with one thing '
        f"changed, {episodes} episodes per point</text>",
    ]
    for row, stage in enumerate(stages):
        y0 = SWEEP_TOP + row * SWEEP_ROW_HEIGHT + 16
        titles = [title for _, title in SWEEP_AXES] + ["One nozzle stuck shut"]
        for column, title in enumerate(titles):
            x0 = SWEEP_LEFT + column * SWEEP_PANEL_WIDTH
            stuck = column == len(SWEEP_AXES)
            panel_width = (SWEEP_STUCK_WIDTH if stuck else SWEEP_PANEL_WIDTH) - 20
            parts.append(f'<text x="{x0}" y="{y0 - 8}">Stage {stage}: {title}</text>')
            parts += percent_grid(x0, panel_width, y0, labelled=column == 0)
            if stuck:
                parts += sweep_stuck_panel(report, stage, x0, y0)
            else:
                parts += sweep_line_panel(report, stage, SWEEP_AXES[column][0], x0, y0)
    for index, (_, name, color) in enumerate(SWEEP_LINES):
        x = SWEEP_LEFT + index * 90
        parts.append(f'<rect x="{x}" y="{height - 19}" width="10" height="10" fill="{color}"/>')
        parts.append(f'<text x="{x + 14}" y="{height - 10}">{name}</text>')
    parts.append(
        f'<text x="{SWEEP_LEFT + 280}" y="{height - 10}" fill="#555">Ring: where it starts to '
        "fail. Dashed line and black ticks: the plain car.</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


FORCE_KINDS = [("wind", "Wind only"), ("shoves", "Shoves only"), ("both", "Wind and shoves")]
FORCE_LINES = [line for line in SWEEP_LINES if line[0] in ("pd", "hybrid")]
FORCE_PANEL_WIDTH = 190


def force_panel(report: dict, stage: str, kind: str, x0: float, y0: float) -> list[str]:
    """One stage and kind of force: success against strength, a line per controller from
    the point with no force."""
    strengths = report["config"]["strengths"]
    width = FORCE_PANEL_WIDTH - 34
    bottom = y0 + SWEEP_PLOT_HEIGHT

    def x_of(strength: float) -> float:
        return x0 + width * strength

    parts = [
        f'<text x="{x_of(strength):.1f}" y="{bottom + 14}" text-anchor="middle" fill="#555">'
        f"{strength:g}</text>"
        for strength in strengths
    ]
    for controller, _, color in FORCE_LINES:
        rates = sweep_rates(report, stage, controller, kind)
        rates |= sweep_rates(report, stage, controller, "none")
        line = " ".join(
            f"{x_of(s):.1f},{bottom - SWEEP_PLOT_HEIGHT * rates[s]:.1f}" for s in strengths
        )
        parts.append(f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="1.8"/>')
    return parts


def outside_forces_svg(report: dict) -> str:
    """The outside-force sweep (`ninelives.outside_force_sweep`): a row per kind of force,
    a panel per stage."""
    stages = report["config"]["stages"]
    width = SWEEP_LEFT + len(stages) * FORCE_PANEL_WIDTH
    height = SWEEP_TOP + len(FORCE_KINDS) * SWEEP_ROW_HEIGHT + 30
    episodes = report["config"]["episodes"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'font-family="system-ui, sans-serif" font-size="11">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{SWEEP_LEFT}" y="18" font-weight="600">Success on MuJoCo against the '
        f"strength of outside forces, {episodes} episodes per point</text>",
    ]
    for row, (kind, title) in enumerate(FORCE_KINDS):
        y0 = SWEEP_TOP + row * SWEEP_ROW_HEIGHT + 16
        for column, stage in enumerate(stages):
            x0 = SWEEP_LEFT + column * FORCE_PANEL_WIDTH
            parts.append(f'<text x="{x0}" y="{y0 - 8}">Stage {stage}: {title}</text>')
            parts += percent_grid(x0, FORCE_PANEL_WIDTH - 34, y0, labelled=column == 0)
            parts += force_panel(report, stage, kind, x0, y0)
    for index, (_, name, color) in enumerate(FORCE_LINES):
        x = SWEEP_LEFT + index * 90
        parts.append(f'<rect x="{x}" y="{height - 19}" width="10" height="10" fill="{color}"/>')
        parts.append(f'<text x="{x + 14}" y="{height - 10}">{name}</text>')
    parts.append(
        f'<text x="{SWEEP_LEFT + 200}" y="{height - 10}" fill="#555">Across: strength, 0 '
        "(none) to 1 (storm wind, full shoves).</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


TRIES_WIDTH, TRIES_HEIGHT = 640, 340
TRIES_PLOT = (60, 40, 600, 280)  # left, top, right, bottom
TRIES_LINES = (("smooth", "Smooth control points", "#1f77b4"), ("cma", "Step CMA-ES", "#d62728"))


def save_tries_svg(report: dict) -> str:
    """The save planner's starts landed against tries per start (`ninelives.save_planner
    tries`), a stepped line per search."""
    left, top, right, bottom = TRIES_PLOT
    cap = report["tries_cap"]
    starts = len(report["searches"]["cma"]["starts"])

    def x(tries: float) -> float:
        return left + (right - left) * tries / cap

    def y(landed: float) -> float:
        return bottom - (bottom - top) * landed / starts

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {TRIES_WIDTH} {TRIES_HEIGHT}" '
        'font-family="system-ui, sans-serif" font-size="11">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{left}" y="20" font-weight="600">Starts landed, of {starts} that PD, the AI '
        "and the Hybrid lose</text>",
    ]
    for tick in range(5):
        landed, tries = starts * tick / 4, cap * tick / 4
        parts.append(
            f'<line x1="{left}" y1="{y(landed):.1f}" x2="{right}" y2="{y(landed):.1f}" '
            'stroke="#ddd"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{y(landed) + 4:.1f}" text-anchor="end">{landed:g}</text>'
        )
        parts.append(
            f'<text x="{x(tries):.1f}" y="{bottom + 16}" text-anchor="middle">{tries:g}</text>'
        )
    parts.append(f'<text x="{right}" y="{bottom + 34}" text-anchor="end">tries per start</text>')
    for index, (method, name, color) in enumerate(TRIES_LINES):
        landed_at = sorted(
            start["tries"]
            for start in report["searches"][method]["starts"]
            if start["guess"] is not None
        )
        points = [(0.0, 0)]
        for count, tries in enumerate(landed_at, start=1):
            points += [(tries, count - 1), (tries, count)]
        points.append((cap, len(landed_at)))
        line = " ".join(f"{x(tries):.1f},{y(landed):.1f}" for tries, landed in points)
        parts.append(f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="2"/>')
        legend = left + index * 170
        parts.append(
            f'<rect x="{legend}" y="{TRIES_HEIGHT - 16}" width="10" height="10" fill="{color}"/>'
        )
        parts.append(f'<text x="{legend + 14}" y="{TRIES_HEIGHT - 7}">{name}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."), help="repo root")
    parser.add_argument("--out", type=Path, default=Path("docs/images"), help="folder for the SVGs")
    args = parser.parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args.out.mkdir(parents=True, exist_ok=True)
    # chart 1: success rate per stage
    by_stage_path = args.out / "results-by-stage.svg"
    by_stage_path.write_text(by_stage_svg(args.repo / "results") + "\n")
    log.info(f"wrote {by_stage_path}")
    # chart 2: the viewer's training curve
    checkpoints = args.repo / "web" / "public" / "checkpoints"
    newest_run = json.loads((checkpoints / "index.json").read_text())["runs"][-1]["run_id"]
    curve = checkpoints / newest_run / "curve.json"
    curve_path = args.out / "viewer-curve.svg"
    curve_path.write_text(curve_svg(curve) + "\n")
    log.info(f"wrote {curve_path}")


if __name__ == "__main__":
    main()
