"""CLAUDE.md is the map agents read instead of searching: every file and folder it names in
backticks must still be there.

A backticked name is a path unless it holds a space, `$`, `<` or `=`, which marks a command or
a placeholder. It is looked up from the repository root, then from the first folder named on
its line, in exact upper and lower case. Fenced code blocks are not read.
"""

import re
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CODE_SPAN = re.compile(r"`([^`]+)`")
NOT_A_PATH = re.compile(r"[\s$<=]")


def named_paths(text: str) -> Iterator[tuple[int, str, str]]:
    """The line number, name and line's first folder ("" if none) of each path in `text`."""
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        names = [name for name in CODE_SPAN.findall(line) if not NOT_A_PATH.search(name)]
        folder = next((name for name in names if name.endswith("/")), "")
        for name in names:
            yield number, name, folder
    if fenced:
        raise ValueError("a code block is not closed, so the paths after it were not checked")


def exists(root: Path, name: str) -> bool:
    """Whether `name` is under `root`. `*` matches within one part, and a final `/` asks for a
    folder. Compared with the folder's listing, because macOS would ignore case.
    """
    found = [root]
    for part in name.rstrip("/").split("/"):
        found = [
            child
            for folder in found
            if folder.is_dir()
            for child in folder.iterdir()
            if fnmatchcase(child.name, part)
        ]
    if name.endswith("/"):
        return any(path.is_dir() for path in found)
    return bool(found)


def missing_paths(text: str, root: Path) -> list[str]:
    """The line and name of every path that `text` names and `root` does not hold."""
    named = list(named_paths(text))
    if not named:
        raise ValueError("no path is named in backticks, so nothing was checked")
    return [
        f"line {number}: {name}"
        for number, name, folder in named
        if not (exists(root, name) or exists(root / folder, name))
    ]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src" / "world").mkdir(parents=True)
    (tmp_path / "src" / "world" / "step.rs").touch()
    (tmp_path / "Notes.md").touch()
    return tmp_path


def test_every_path_in_the_map_exists() -> None:
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")

    missing = missing_paths(text, REPO)

    assert missing == [], "CLAUDE.md names what is not there: update the map"


@pytest.mark.parametrize(
    "line",
    [
        "`Notes.md`, `src/`, `src/world/step.rs`",
        "`src/`: `world/step.rs`, `world/`",
        "`src/world/*.rs`, `*.md`",
        "`src/`, then `cargo test`, `<name>/policy.json`, `$V/bin/python`, `A=1`",
        "`Notes.md`\n```bash\ncat `gone.md`\n```",
    ],
)
def test_what_is_there_and_what_is_not_a_path_pass(repo: Path, line: str) -> None:
    assert missing_paths(line, repo) == []


@pytest.mark.parametrize(
    "name",
    [
        "gone.md",
        "gone/",
        "src/*.py",
        "notes.md",
        "Notes.md/",
        "world/step.rs",
    ],
)
def test_a_name_that_is_not_there_is_reported_with_its_line(repo: Path, name: str) -> None:
    assert missing_paths(f"# Map\n`{name}`", repo) == [f"line 2: {name}"]


@pytest.mark.parametrize(
    "text, message",
    [
        ("No names, only `a command`.", "no path is named"),
        ("`Notes.md`\n```bash\n`gone.md`", "not closed"),
    ],
)
def test_a_map_that_cannot_be_checked_is_refused(repo: Path, text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        missing_paths(text, repo)
