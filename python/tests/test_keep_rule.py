"""Keep-or-revert rule tests. Every score here is made up, not a result."""

import math

import pytest

from ninelives.keep_rule import keep_or_revert


def scores(**rates) -> dict:
    """Cells with the given success rates."""
    return {cell: {"success_rate": rate} for cell, rate in rates.items()}


def test_a_clear_gain_is_kept():
    verdict = keep_or_revert(scores(A=0.80, B=0.95), scores(A=0.90, B=0.95), 1)

    assert verdict.decision == "kept"
    assert "gained 5 points" in verdict.reason


def test_a_gain_of_exactly_the_margin_is_kept():
    verdict = keep_or_revert(scores(A=0.80, B=0.80), scores(A=0.81, B=0.81), 1)

    assert verdict.decision == "kept"


def test_a_gain_below_the_margin_is_reverted():
    verdict = keep_or_revert(scores(A=0.80, B=0.80), scores(A=0.809, B=0.809), 1)

    assert verdict.decision == "reverted"
    assert "gain too small" in verdict.reason


def test_a_tie_is_reverted():
    same = scores(A=0.80, B=0.95)

    verdict = keep_or_revert(same, same, 1)

    assert verdict.decision == "reverted"
    assert "+0 points" in verdict.reason


def test_a_stage_loss_is_reverted_although_the_mean_gains_enough():
    verdict = keep_or_revert(scores(A=0.80, B=0.95), scores(A=0.90, B=0.939), 1)

    assert verdict.decision == "reverted"
    assert "stage loss: B lost 1.1 points" in verdict.reason


def test_the_worst_stage_is_the_one_named():
    verdict = keep_or_revert(scores(A=0.80, B=0.95), scores(A=0.78, B=0.90), 1)

    assert "stage loss: B lost 5 points" in verdict.reason


def test_a_stage_loss_of_exactly_one_point_is_allowed():
    verdict = keep_or_revert(scores(A=0.80, B=0.95), scores(A=0.90, B=0.94), 1)

    assert verdict.decision == "kept"


FULL = scores(A=0.80, B=0.95)


@pytest.mark.parametrize(
    ("partial", "named"),
    [
        (scores(A=0.90), "has no cell B"),
        (scores(A=0.90, B=None), "has no success_rate for B"),
        ({"A": {"success_rate": 0.90}, "B": {"episodes": 2}}, "has no success_rate for B"),
        (scores(A=0.90, B=math.nan), "has no success_rate for B"),
        ({}, "has no cells"),
    ],
)
@pytest.mark.parametrize("side", ["best", "candidate"])
def test_a_missing_score_is_reverted_and_named(side, partial, named):
    sides = {"best": FULL, "candidate": FULL, side: partial}

    verdict = keep_or_revert(sides["best"], sides["candidate"], 1)

    assert verdict.decision == "reverted"
    assert f"missing score: {side} {named}" == verdict.reason


def test_two_empty_scores_are_reverted():
    verdict = keep_or_revert({}, {}, 1)

    assert verdict.decision == "reverted"
    assert "has no cells" in verdict.reason


@pytest.mark.parametrize("margin", [0, -1, math.nan, math.inf, None, True])
def test_a_margin_that_is_not_a_number_above_zero_is_refused(margin):
    with pytest.raises(ValueError, match="margin"):
        keep_or_revert(FULL, FULL, margin)
