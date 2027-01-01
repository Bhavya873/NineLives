"""Lists, checks, shows and compares training setups (docs/training-setup.md).

    python -m ninelives.training_setup list
    python -m ninelives.training_setup check configs/train/example.yaml
    python -m ninelives.training_setup show configs/train/example.yaml --set ppo.gamma=0.995
    python -m ninelives.training_setup diff configs/train/base.yaml configs/train/example.yaml

Every command but `list` takes the files `train --config` takes.
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

from ninelives import setup_loader
from ninelives.saved_settings import settings_hash
from ninelives.setup_loader import Setup, effective_values, load_setup, preset_names
from ninelives.setup_parts import PARTS, Setting
from ninelives.sim_config import CARS


def base_source(setup: Setup, setting: Setting) -> str:
    """The file a value no preset, `set` or `--set` gave comes from."""
    reward_override = (
        setting.source == "reward"
        and setting.path.removeprefix("weights.") in setup.config.reward_overrides
    )
    if setup.start is not None or reward_override:
        return setup.path.name
    if setting.source == "train":
        return setup_loader.BASE_PATH.name if setup.has_parts else setup.path.name
    if setting.source == "car":
        return "default" if setup.has_parts else setup.path.name
    files = CARS[setup.config.inputs.car]
    if setting.source == "vehicle":
        return files.vehicle.name
    if setting.source == "modes":
        if not setting.path.startswith("pressure_air."):
            return files.modes.name
        if files.pressure_air is None:
            car = setup.config.inputs.car
            raise ValueError(f"{setting.path}: car {car!r} has no pressure air table")
        return files.pressure_air.name
    return f"{setting.source}.toml"


# The widest a column of `show` is padded to.
MAX_PADDED_CELL = 60


def change_label(setting: Setting, frozen: bool) -> str:
    if setting.refused:
        return "fixed"
    return "locked" if frozen and setting.world else "free"


def show_table(setup: Setup) -> list[str]:
    """One line per setting: name, value, source, world or learning, and whether it
    is fixed (no setup with parts can set it), locked or free."""
    frozen = setup_loader.FREEZE_PATH.exists()
    rows = [("setting", "value", "source", "kind", "change")]
    for name, (setting, value) in sorted(effective_values(setup).items()):
        rows.append(
            (
                name,
                json.dumps(value),
                setup.sources.get(name) or base_source(setup, setting),
                "world" if setting.world else "learning",
                change_label(setting, frozen),
            )
        )
    # A long text pushes only its own line out, not the column of every other one.
    widths = [
        min(max(len(row[column]) for row in rows), MAX_PADDED_CELL)
        for column in range(len(rows[0]))
    ]
    lines = [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]
    note = (
        f"world settings locked by {setup_loader.FREEZE_PATH.name}" if frozen else "no freeze yet"
    )
    return [note, *lines]


def diff_lines(first: Setup, second: Setup) -> list[str]:
    """`name: first value -> second value` for every setting in which they differ."""
    before, after = effective_values(first), effective_values(second)
    lines = []
    for name in sorted({*before, *after}):
        old = json.dumps(before[name][1]) if name in before else "not set"
        new = json.dumps(after[name][1]) if name in after else "not set"
        if old != new:
            lines.append(f"{name}: {old} -> {new}")
    return lines


def list_lines() -> list[str]:
    """Each part and its presets."""
    return [f"{part}: {', '.join(preset_names(part))}" for part in PARTS]


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect training setups.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="the parts and their presets")
    for name, help_text in (("check", "refuse a wrong setup"), ("show", "every setting")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("file", type=Path)
        command.add_argument("--set", action="append", default=[], metavar="PART.KEY=VALUE")
    command = commands.add_parser("diff", help="the settings in which two setups differ")
    command.add_argument("first", type=Path)
    command.add_argument("second", type=Path)
    return parser.parse_args(argv)


def output(args: argparse.Namespace) -> list[str]:
    if args.command == "list":
        return list_lines()
    if args.command == "diff":
        return diff_lines(load_setup(args.first), load_setup(args.second))
    setup = load_setup(args.file, args.set)
    if args.command == "show":
        return show_table(setup)
    return [f"{args.file}: ok, settings hash {settings_hash(setup.config)}"]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        lines = output(args)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(str(error)) from error
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
