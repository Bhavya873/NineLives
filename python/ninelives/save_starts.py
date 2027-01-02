"""The starts of a stage as the controllers fly them: who lands each, and the guesses a
search of it begins from."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from ninelives.save_config import CONTROLLERS
from ninelives.save_flights import NOZZLES, PHYSICS_STEPS_PER_CONTROL_STEP, Flown, Flyer
from ninelives.save_search import Guess

# Seeds flown at once, which bounds the memory their throttle tables take.
BLOCK = 250


@dataclass(frozen=True)
class Start:
    seed: int
    # The flip plate or scripted entry it began with, if any.
    preset: str | None
    # What each of `CONTROLLERS` landed it with: its throttle table, by name.
    landings: dict[str, np.ndarray]
    # What the searches can begin from, by name (`save_config.GUESSES`).
    guesses: dict[str, Guess]


def take_off_step(flown: Flown, car: int) -> int:
    """The control step the car's longest flight began on."""
    return int(flown.tracker.longest_flight_start[car]) // PHYSICS_STEPS_PER_CONTROL_STEP


def fly_starts(flyer: Flyer, first_seed: int, count: int) -> list[Start]:
    """Every controller on the `count` starts from `first_seed`, but for the impossible
    stage G scenarios, which are not flown."""
    flights = {name: flyer.controller(name, first_seed, count) for name in CONTROLLERS}
    off = flyer.outcome("off", first_seed, count)
    starts = []
    for car, episode in enumerate(off.episodes):
        seed = episode["seed"]
        steps = flyer.control_steps(seed)
        nothing = np.zeros((steps, NOZZLES), np.float32)
        guesses = {"none": Guess("none", nothing, take_off_step(off, car))}
        landings = {}
        for name, (flown, tables) in flights.items():
            table = tables[car][:steps].copy()
            guesses[name] = Guess(name, table, take_off_step(flown, car))
            if flown.episodes[car]["success"]:
                landings[name] = table
        starts.append(Start(seed, episode["preset"], landings, guesses))
    return starts


def starts_from(flyer: Flyer, first_seed: int, count: int | None = None) -> Iterator[Start]:
    """The starts from `first_seed` in order: `count` of them, or without end."""
    flown = 0
    while count is None or flown < count:
        block = BLOCK if count is None else min(BLOCK, count - flown)
        yield from fly_starts(flyer, first_seed + flown, block)
        flown += block
