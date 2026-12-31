"""Searching one start for thruster commands that land it.

A try is a guess's throttle table (what PD or the AI commanded, or nothing) plus offsets
on each nozzle group over one window of the flight, clamped to 0..1. Two searches set the
offsets: "smooth" draws a few points per group joined by a curve, with noise that shrinks
each round; "cma" is CMA-ES (diagonal) on one value per group per short time step.
Both search every guess side by side and fly a round as one batch.
"""

from dataclasses import dataclass
from typing import Any

import cma
import numpy as np

from ninelives.save_config import SearchSettings
from ninelives.save_flights import (
    CONTROL_STEPS_PER_S,
    NOZZLES,
    PHYSICS_STEPS_PER_CONTROL_STEP,
    Flown,
    Flyer,
    tilt_rad,
)
from ninelives_sim import nozzle_names, physics_dt_s

# A crash, and on top of it leaving the course, in the units of `distance_to_landing`.
CRASH_PENALTY = 1.0
OUT_OF_BOUNDS_PENALTY = 1.0
# What a missing second of wheels-down time costs beside a 90 degree tilt.
WHEELS_DOWN_WEIGHT = 2.0


def distance_to_landing(flown: Flown, car: int, hold_steps: int) -> float:
    """How far one car was from landing: 0 if it landed, else its tilt, spin, fall and
    sideways speed at touchdown, its tilt at the end, its heading error and the
    wheels-down time it lacked, each near 1 when clearly too much."""
    episode = flown.episodes[car]
    if episode["success"]:
        return 0.0
    tilt, spin, fall, side = flown.tracker.touch[car]
    if np.isnan(tilt):
        # It never touched down after a flight: take the worst of each.
        tilt, spin, fall, side = np.pi, 10.0, 10.0, 10.0
    heading = episode["landing_heading_error_deg"] or 0.0
    lacking = max(0.0, 1.0 - flown.tracker.longest_wheels_run[car] / hold_steps)
    crash = episode["crash_cause"]
    return float(
        tilt / (np.pi / 2)
        + spin / 5.0
        + fall / 6.0
        + side / 10.0
        + tilt_rad(flown.tracker.last_row[car : car + 1])[0] / (np.pi / 2)
        + min(heading / 30.0, 3.0)
        + lacking * WHEELS_DOWN_WEIGHT
        + (CRASH_PENALTY if crash else 0.0)
        + (OUT_OF_BOUNDS_PENALTY if crash == "out_of_bounds" else 0.0)
    )


def smooth_basis(window_steps: int, points: int) -> np.ndarray:
    """window_steps × points: a Catmull-Rom curve through `points` evenly spaced values."""
    positions = np.linspace(0.0, points - 1, window_steps)
    basis = np.zeros((window_steps, points))
    for row, position in enumerate(positions):
        left = min(int(position), points - 2)
        t = position - left
        weights = (
            (-t + 2 * t**2 - t**3) / 2,
            (2 - 5 * t**2 + 3 * t**3) / 2,
            (t + 4 * t**2 - 3 * t**3) / 2,
            (-(t**2) + t**3) / 2,
        )
        for offset, weight in enumerate(weights, start=-1):
            # The end points stand in for the neighbours they do not have.
            basis[row, min(max(left + offset, 0), points - 1)] += weight
    return basis


def step_basis(window_steps: int, hold_steps: int) -> np.ndarray:
    """window_steps × knots: each knot held for `hold_steps` control steps."""
    knot = np.arange(window_steps) // hold_steps
    return np.eye(knot[-1] + 1)[knot]


def group_matrix(groups: tuple[tuple[str, ...], ...]) -> np.ndarray:
    """groups × nozzles: which nozzles each group's value goes to."""
    matrix = np.zeros((len(groups), NOZZLES))
    for row, group in enumerate(groups):
        for name in group:
            matrix[row, nozzle_names().index(name)] = 1.0
    return matrix


@dataclass(frozen=True)
class Shape:
    """How a search's knots become throttle offsets."""

    basis: np.ndarray
    groups: np.ndarray

    @classmethod
    def of(cls, method: str, settings: SearchSettings, stage: str) -> "Shape":
        window_steps = round(settings.window_s[stage] * CONTROL_STEPS_PER_S)
        if method == "smooth":
            basis = smooth_basis(window_steps, settings.smooth_points)
        else:
            basis = step_basis(window_steps, round(settings.cma_step_s * CONTROL_STEPS_PER_S))
        return cls(basis, group_matrix(settings.nozzle_groups))

    @property
    def knots(self) -> tuple[int, int]:
        return self.basis.shape[1], self.groups.shape[0]

    def tables(self, guess: np.ndarray, start: int, knots: np.ndarray) -> np.ndarray:
        """tries × control steps × nozzles: `guess` with each try's offsets from `start`."""
        tables = np.repeat(guess[None], len(knots), axis=0)
        offsets = np.einsum("sk,nkg,gj->nsj", self.basis, knots, self.groups)
        end = min(start + offsets.shape[1], len(guess))
        tables[:, start:end] += offsets[:, : end - start].astype(np.float32)
        return np.clip(tables, 0.0, 1.0, out=tables)


class SmoothSearch:
    """Noise around the best try so far, shrinking each round. The first try is the guess."""

    def __init__(
        self, shape: Shape, settings: SearchSettings, rounds: int, rng: np.random.Generator
    ) -> None:
        self.shape, self.rng = shape, rng
        self.tries = settings.population
        self.sigma = settings.smooth_sigma_first
        ratio = settings.smooth_sigma_last / settings.smooth_sigma_first
        self.shrink = ratio ** (1.0 / max(rounds - 1, 1))
        self.best = np.zeros(shape.knots)
        self.best_score = np.inf

    def ask(self) -> np.ndarray:
        noise = self.rng.standard_normal((self.tries, *self.shape.knots)) * self.sigma
        knots = np.clip(self.best + noise, -1.0, 1.0)
        if not np.isfinite(self.best_score):
            knots[0] = 0.0
        return knots

    def tell(self, knots: np.ndarray, scores: np.ndarray) -> None:
        winner = int(np.argmin(scores))
        if scores[winner] < self.best_score:
            self.best, self.best_score = knots[winner].copy(), float(scores[winner])
        self.sigma *= self.shrink


class CmaSearch:
    """CMA-ES with a diagonal covariance over every knot, starting at the guess."""

    def __init__(
        self, shape: Shape, settings: SearchSettings, rounds: int, rng: np.random.Generator
    ) -> None:
        self.shape = shape
        self.strategy = cma.CMAEvolutionStrategy(
            np.zeros(shape.knots[0] * shape.knots[1]),
            settings.cma_sigma,
            {
                "popsize": settings.population,
                "CMA_diagonal": True,
                "maxiter": rounds,
                # Its own generator, so that no other search moves it.
                "randn": lambda *size: rng.standard_normal(size),
                "seed": np.nan,
                "verbose": -9,
            },
        )
        self.asked: list[np.ndarray] = []

    def ask(self) -> np.ndarray:
        self.asked = self.strategy.ask()
        return np.array(self.asked).reshape(len(self.asked), *self.shape.knots)

    def tell(self, knots: np.ndarray, scores: np.ndarray) -> None:
        self.strategy.tell(self.asked, list(scores))


SEARCHES: dict[str, Any] = {"smooth": SmoothSearch, "cma": CmaSearch}


@dataclass(frozen=True)
class Guess:
    """A table to search around, and the control step its own longest flight began on."""

    name: str
    table: np.ndarray
    take_off_step: int

    def window_start(self, release_step: int) -> int:
        """The control step the offsets begin on: the flight's start, and no earlier than
        the physics step `release_step` the thrusters unlock on."""
        return max(release_step // PHYSICS_STEPS_PER_CONTROL_STEP, self.take_off_step)


@dataclass(frozen=True)
class Found:
    """A landing, as what rebuilds its table."""

    guess: str
    window_start: int
    knots: np.ndarray


@dataclass(frozen=True)
class SearchResult:
    found: Found | None
    # Simulator runs flown, replays apart.
    tries: int
    replay_failures: int


def search_start(
    flyer: Flyer,
    settings: SearchSettings,
    method: str,
    seed: int,
    guesses: list[Guess],
    release_step: int,
    tries_per_start: int,
) -> SearchResult:
    """Searches the start `seed` until a landing replays or the tries run out."""
    shape = Shape.of(method, settings, flyer.stage)
    rounds = tries_per_start // (settings.population * len(guesses))
    starts = [guess.window_start(release_step) for guess in guesses]
    searches = [
        SEARCHES[method](
            shape, settings, rounds, np.random.default_rng([settings.random_seed, seed, index])
        )
        for index in range(len(guesses))
    ]
    hold_steps = round(flyer.success_hold_s / physics_dt_s())
    tries = failures = 0
    for _ in range(rounds):
        asked = [search.ask() for search in searches]
        tables = np.concatenate(
            [
                shape.tables(guess.table, start, knots)
                for guess, start, knots in zip(guesses, starts, asked, strict=True)
            ]
        )
        flown = flyer.plans(seed, tables)
        tries += len(tables)
        scores = np.array(
            [distance_to_landing(flown, car, hold_steps) for car in range(len(tables))]
        )
        for car in np.flatnonzero(flown.landed()):
            if flyer.lands_again(seed, tables[car]):
                which, knot = divmod(int(car), settings.population)
                found = Found(guesses[which].name, starts[which], asked[which][knot])
                return SearchResult(found, tries, failures)
            failures += 1
        for search, knots, part in zip(
            searches, asked, np.split(scores, len(searches)), strict=True
        ):
            search.tell(knots, part)
    return SearchResult(None, tries, failures)
