"""The rule that decides whether an experiment's change stays.

Scores have the shape of `TrialRecord.scores`: cell name (stage and mode) to eval summary.
The score of a cell is its `success_rate`, and a point is one percent of episodes (0.01).
A change is kept only if the unweighted mean over the cells beats the best by at least the
margin and no cell loses more than MAX_STAGE_LOSS_POINTS. Anything else is reverted,
including a score that cannot be compared. Both scores must come from the same seeds and
episode counts; the caller sees to that.
"""

from dataclasses import dataclass

from ninelives.trial_log import is_number

MAX_STAGE_LOSS_POINTS = 1.0

Scores = dict[str, dict[str, float | None]]


@dataclass(frozen=True)
class Verdict:
    """What to do with a change, and why."""

    # "kept" or "reverted", as TrialRecord.decision takes it.
    decision: str
    reason: str


def keep_or_revert(best: Scores, candidate: Scores, margin_points: float) -> Verdict:
    """Compares the `candidate` scores of a change with the `best` scores so far.
    Raises ValueError if `margin_points` is not a number above 0."""
    if not is_number(margin_points) or margin_points <= 0:
        raise ValueError(f"the margin must be a number of points above 0, not {margin_points!r}")

    missing = missing_score(best, candidate)
    if missing:
        return Verdict("reverted", f"missing score: {missing}")

    gains = {
        cell: in_points(candidate[cell]["success_rate"] - best[cell]["success_rate"])
        for cell in sorted(best)
    }
    worst = min(gains, key=gains.__getitem__)
    if -gains[worst] > MAX_STAGE_LOSS_POINTS:
        return Verdict(
            "reverted",
            f"stage loss: {worst} lost {-gains[worst]:g} points, "
            f"more than the {MAX_STAGE_LOSS_POINTS:g} allowed",
        )

    gain = round(sum(gains.values()) / len(gains), 4)
    if gain < margin_points:
        return Verdict(
            "reverted",
            f"gain too small: the mean changed by {gain:+g} points, "
            f"below the margin of {margin_points:g}",
        )
    return Verdict(
        "kept",
        f"the mean gained {gain:g} points, meeting the margin of {margin_points:g}, "
        f"and no stage lost more than {MAX_STAGE_LOSS_POINTS:g}",
    )


def in_points(difference: float) -> float:
    """A difference of two rates in points, rounded so that float error (0.95 - 0.94 is a
    little over 0.01) does not decide a case that sits on a limit."""
    return round(difference * 100, 4)


def missing_score(best: Scores, candidate: Scores) -> str | None:
    """What stops the two from being compared cell by cell, or None if nothing does."""
    sides = {"best": best, "candidate": candidate}
    for side, scores in sides.items():
        if not scores:
            return f"{side} has no cells"
    for cell in sorted(best.keys() | candidate.keys()):
        for side, scores in sides.items():
            if cell not in scores:
                return f"{side} has no cell {cell}"
            if not is_number(scores[cell].get("success_rate")):
                return f"{side} has no success_rate for {cell}"
    return None
