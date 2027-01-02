"""docs/landing-examples.md still says what the code says. Its measures differ a little by
platform, so only its limits, verdicts and reasons are compared, and its pictures counted.
Skipped without the C++ build (CONTRIBUTING.md); drawing needs OpenGL, so it is not
tested."""

import re

import pytest
from PIL import Image

from ninelives.clean_landing import load_limits

pytest.importorskip("ninelives_mujoco")

from landing_examples import (  # noqa: E402
    PAGE_PATH,
    PANEL_PX,
    PICTURES,
    examples,
    limits_section,
    verdict_lines,
)

PAGE = PAGE_PATH.read_text()


def section(name: str) -> str:
    [found] = [part for part in PAGE.split("\n### ")[1:] if f"\n`{name}`, Stage" in part]
    return found


def test_the_page_lists_the_limits_the_code_reads():
    assert limits_section(load_limits()) in PAGE


def test_the_page_gives_every_ending_the_verdicts_the_code_gives_it():
    flown = examples()
    limits = load_limits()

    assert len(flown) == PAGE.count("\n### ") == 24
    for example in flown:
        lines = "\n".join(verdict_lines(example, limits))
        assert lines in section(example.ending.name), example.ending.name


def test_the_page_shows_24_pictures_that_exist():
    linked = re.findall(rf"!\[[^\]]+\]\(({PICTURES}/\w+\.png)\)", PAGE)

    assert len(set(linked)) == len(linked) == 24
    for link in linked:
        with Image.open(PAGE_PATH.parent / link) as picture:
            assert picture.size == (3 * PANEL_PX[0], PANEL_PX[1])
