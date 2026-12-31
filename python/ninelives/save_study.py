"""Choosing the search, on starts that PD, the AI and the Hybrid all lose: landings against
tries on the first of them, then the two searches on the next ones at equal simulator runs.
"""

import itertools
import logging
from typing import Any

from ninelives.save_config import METHODS, PlannerConfig
from ninelives.save_flights import Flyer
from ninelives.save_search import SearchResult, search_start
from ninelives.save_starts import Start, starts_from

log = logging.getLogger(__name__)


def lost_starts(flyer: Flyer, first_seed: int, count: int) -> list[Start]:
    """The first `count` starts from `first_seed` that no controller lands."""
    lost = (start for start in starts_from(flyer, first_seed) if not start.landings)
    return list(itertools.islice(lost, count))


def search_all(
    flyer: Flyer, config: PlannerConfig, method: str, starts: list[Start], tries: int
) -> list[SearchResult]:
    results = []
    for number, start in enumerate(starts, start=1):
        guesses = [start.guesses[name] for name in config.search.guesses]
        release = flyer.probe(start.seed).release_step
        result = search_start(flyer, config.search, method, start.seed, guesses, release, tries)
        results.append(result)
        landed = sum(r.found is not None for r in results)
        log.info(f"{method} {number}/{len(starts)}: seed {start.seed}, {landed} landed")
    return results


def summary(starts: list[Start], results: list[SearchResult]) -> dict[str, Any]:
    return {
        "landed": sum(result.found is not None for result in results),
        "tries": sum(result.tries for result in results),
        "replay_failures": sum(result.replay_failures for result in results),
        "starts": [
            {
                "seed": start.seed,
                "tries": result.tries,
                "guess": None if result.found is None else result.found.guess,
            }
            for start, result in zip(starts, results, strict=True)
        ],
    }


def run_tries(flyer: Flyer, config: PlannerConfig) -> dict[str, Any]:
    """Both searches on the plot's starts, `plot_tries` tries each."""
    study = config.study
    starts = lost_starts(flyer, study.first_seed, study.plot_starts)
    return {
        "tries_cap": study.plot_tries,
        "searches": {
            method: summary(starts, search_all(flyer, config, method, starts, study.plot_tries))
            for method in METHODS
        },
    }


def keeps_smooth(smooth: int, cma: int, margin: float) -> bool:
    """Whether the smooth search found at least `margin` more landings than CMA-ES."""
    # Rounded so that exactly the margin counts, whatever the float rounding.
    return smooth > cma and smooth >= round((1.0 + margin) * cma, 6)


def run_compare(flyer: Flyer, config: PlannerConfig) -> dict[str, Any]:
    """Both searches on the starts after the plot's, at the committed tries per start."""
    study, tries = config.study, config.search.tries_per_start
    starts = lost_starts(flyer, study.first_seed, study.plot_starts + study.compare_starts)
    starts = starts[study.plot_starts :]
    searches = {
        method: summary(starts, search_all(flyer, config, method, starts, tries))
        for method in METHODS
    }
    kept = keeps_smooth(searches["smooth"]["landed"], searches["cma"]["landed"], study.keep_margin)
    return {
        "tries_cap": tries,
        "keep_margin": study.keep_margin,
        "keep": "smooth" if kept else "cma",
        "searches": searches,
    }
