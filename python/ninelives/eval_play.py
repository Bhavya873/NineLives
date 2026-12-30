"""The `play` eval cell (docs/contracts/play-moments.md): a controller flies the held-out
shared moments, which training never starts from.

    python -m ninelives.eval_play --controller hybrid --policy models/policy.json --out <dir>

Writes `<dir>/eval_<controller>_play.json`: the success rate, one row per moment (id and
outcome, not the moment) and the hashes `ninelives.promote` compares, `moments_hash` among
them. It goes to `--report` or `--best` beside that side's `ninelives.eval` reports.
"""

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from ninelives.eval import RESULTS_DIR
from ninelives.play_moments import DEFAULT_MOMENTS_PATH, MomentFile, as_jsonl, read_moments
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import load_sim_config
from ninelives_sim import fly_play_moments

log = logging.getLogger(__name__)

PLAY_CELL = "play"
# The fewest held-out moments the cell may be scored on. It counts as much as any other
# cell in the keep rule's mean, so a handful of moments must not decide a promotion.
MIN_HELD_OUT = 20


def evaluate_play(controller: str, moments: MomentFile, policy: Path) -> dict[str, Any]:
    """The report of `controller` on the held-out moments of `moments`, each replayed in
    its own mode. `policy` is the exported policy file the AI and Hybrid load."""
    held_out = moments.held_out()
    if len(held_out) < MIN_HELD_OUT:
        raise SystemExit(
            f"{moments.path} has {len(held_out)} held-out moments among its "
            f"{len(moments.moments)}; the play cell needs at least {MIN_HELD_OUT}"
        )
    policy_json = policy.read_text() if controller in ("ai", "hybrid") else None
    config = load_sim_config()
    flights = fly_play_moments(controller, config, as_jsonl(held_out), policy_json)
    rows = [
        {"id": moment_id, "success": landed, "ai_had_nozzles": ai_had_nozzles}
        for moment_id, landed, ai_had_nozzles in flights
    ]
    return {
        "cell": PLAY_CELL,
        "controller": controller,
        "moments_hash": moments.file_hash,
        **provenance(config, policy_json),
        "summary": {
            "episodes": len(rows),
            "success_rate": sum(row["success"] for row in rows) / len(rows),
            "ai_had_nozzles": sum(row["ai_had_nozzles"] for row in rows),
        },
        "episodes": rows,
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Score a controller on held-out moments.")
    parser.add_argument("--controller", choices=["off", "pd", "ai", "hybrid"], default="hybrid")
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai")
    parser.add_argument("--moments", type=Path, default=DEFAULT_MOMENTS_PATH)
    parser.add_argument(
        "--out", type=Path, default=RESULTS_DIR, help="the folder to write the report in"
    )
    args = parser.parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        moments = read_moments(args.moments)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    report = evaluate_play(args.controller, moments, args.policy)
    # the result goes to stdout
    print(json.dumps(report["summary"], indent=2))
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"eval_{args.controller}_play.json"
    path.write_text(json.dumps(report, separators=(",", ":")))
    log.info(f"wrote {path}")


if __name__ == "__main__":
    main()
