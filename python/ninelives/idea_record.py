"""The file of one idea, `docs/ideas/<name>.yaml` (docs/ideas.md): the plan written before
its scored runs, a person's note, and what came of it. The plan must stay as it was first
committed, which git is asked for here.
"""

import re
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from ninelives.compare_policies import group_rule
from ninelives.safe_files import write_atomically
from ninelives.saved_settings import BlockDumper
from ninelives.sim_config import CARS
from ninelives.train_config import ALL_STAGE_NAMES, VALIDATION_SEEDS
from ninelives.trial_log import check_started_utc, is_number

IDEAS_DIR = Path("docs") / "ideas"
IDEA_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MODES = ("realistic", "arcade")
MEASURES = ("gap", "broken")
DECISIONS = ("kept", "dropped", "unclear")


@dataclass(frozen=True)
class Check:
    """One line of the pass rule: `arm` against the arm `against`."""

    name: str
    # "gap": success of `arm` minus `against`, in points, must reach `limit`.
    # "broken": `arm` may lose at most `limit` percent of the runs `against` landed.
    measure: str
    arm: str
    against: str
    limit: float
    # The seeds it is judged on, as `compare_policies --group` takes them; None: all.
    group: str | None = None
    # The training seeds it takes from each trained arm; None: all.
    seeds: list[int] | None = None


@dataclass(frozen=True)
class Plan:
    """What was said before any scored run."""

    idea: str
    prediction: str
    started_utc: str
    stage: str
    mode: str
    car: str
    randomized: bool
    first_seed: int
    episodes: int
    # Each arm's training seeds, none for a fixed controller such as PD.
    arms: dict[str, list[int]]
    checks: list[Check]

    def training_seeds(self, check: Check, arm: str) -> list[int]:
        """The training seeds of `arm` that `check` takes; none for an untrained arm."""
        trained = self.arms[arm]
        return trained if check.seeds is None or not trained else check.seeds


@dataclass(frozen=True)
class Record:
    plan: Plan
    # A person's own words, never written by a command.
    note: str = ""
    # None until the idea is finished.
    result: dict[str, Any] | None = None


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check_training_seed_list(seeds: list[int], what: str) -> None:
    whole = isinstance(seeds, list) and all(type(seed) is int and seed >= 0 for seed in seeds)
    require(whole and len(set(seeds)) == len(seeds), f"{what} must be distinct whole numbers")


def check_rule(plan: Plan, check: Check) -> None:
    """Raises ValueError naming what is wrong with one check of `plan`."""
    what = f"check {check.name!r}"
    require(check.measure in MEASURES, f"{what}: measure must be one of {', '.join(MEASURES)}")
    for arm in (check.arm, check.against):
        require(arm in plan.arms, f"{what}: there is no arm {arm!r}")
    require(check.arm != check.against, f"{what}: arm and against are both {check.arm!r}")
    require(is_number(check.limit), f"{what}: limit must be a number, not {check.limit!r}")
    if check.group is not None:
        require(isinstance(check.group, str), f"{what}: group must be a text")
        group_rule(check.group)
    if check.seeds is not None:
        check_training_seed_list(check.seeds, f"{what}: seeds")
        trained = [plan.arms[arm] for arm in (check.arm, check.against) if plan.arms[arm]]
        require(bool(check.seeds and trained), f"{what}: it takes no training seed of any arm")
        unknown = sorted({seed for seeds in trained for seed in set(check.seeds) - set(seeds)})
        require(not unknown, f"{what}: a trained arm has no training seed {unknown}")
    if check.measure == "broken":
        require(0 <= check.limit <= 100, f"{what}: limit is a percentage from 0 to 100")
        require(
            len(plan.training_seeds(check, check.against)) <= 1,
            f"{what}: broken needs one batch to compare with, so {check.against!r} may give "
            "one training seed at most",
        )


def check_plan(plan: Plan) -> None:
    """Raises ValueError naming the first thing wrong with `plan`."""
    require(is_text(plan.idea), "idea must be a non-empty text")
    require(is_text(plan.prediction), "prediction must be a non-empty text")
    check_started_utc(plan.started_utc)
    require(plan.stage in ALL_STAGE_NAMES, f"there is no stage {plan.stage!r}")
    require(plan.mode in MODES, f"mode must be one of {', '.join(MODES)}, not {plan.mode!r}")
    require(plan.car in CARS, f"car must be one of {', '.join(CARS)}, not {plan.car!r}")
    require(type(plan.randomized) is bool, "randomized must be true or false")
    require(type(plan.first_seed) is int and plan.first_seed >= 0, "first_seed must be 0 or more")
    require(type(plan.episodes) is int and plan.episodes >= 1, "episodes must be 1 or more")
    last = plan.first_seed + plan.episodes - 1
    require(
        last < VALIDATION_SEEDS.stop,
        f"seed {last} is an exam seed ({VALIDATION_SEEDS.stop} and up), which no idea may use",
    )
    require(isinstance(plan.arms, dict) and bool(plan.arms), "name at least one arm")
    for arm, seeds in plan.arms.items():
        require(is_text(arm), f"an arm's name must be a non-empty text, not {arm!r}")
        check_training_seed_list(seeds, f"arm {arm!r}: training seeds")
    require(bool(plan.checks), "name at least one check")
    names = [check.name for check in plan.checks]
    require(all(map(is_text, names)), "every check needs a name")
    require(len(set(names)) == len(names), f"two checks share a name: {', '.join(names)}")
    for check in plan.checks:
        check_rule(plan, check)
    used = {arm for check in plan.checks for arm in (check.arm, check.against)}
    unused = sorted(set(plan.arms) - used)
    require(not unused, f"no check uses the arm {', '.join(unused)}")


def plan_dict(plan: Plan) -> dict[str, Any]:
    """The plan as its file holds it: a check without a group or seeds leaves them out."""
    data = asdict(plan)
    data["checks"] = [
        {name: value for name, value in check.items() if value is not None}
        for check in data["checks"]
    ]
    return data


def changed_fields(before: Plan, after: Plan) -> list[str]:
    """The names of the plan's fields that differ."""
    old, new = plan_dict(before), plan_dict(after)
    return [name for name in old if old[name] != new[name]]


def parse_record(text: str, source: str) -> Record:
    """The record in `text`; raises ValueError naming `source` and what is wrong."""
    try:
        data = yaml.safe_load(text)
        require(set(data) == {"plan", "note", "result"}, "it holds plan, note and result")
        fields = dict(data["plan"])
        checks = [Check(**check) for check in fields.pop("checks")]
        record = Record(Plan(**fields, checks=checks), data["note"], data["result"])
        check_plan(record.plan)
        require(isinstance(record.note, str), "note must be a text")
        if record.result is not None:
            require(record.result["decision"] in DECISIONS, "the result has no known decision")
            require(is_text(record.result["reason"]), "the result has no reason")
    except (yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{source} is not an idea record: {error}") from error
    return record


def record_path(repo: Path, name: str) -> Path:
    require(
        IDEA_NAME.fullmatch(name) is not None,
        f"an idea's name is small letters and digits joined by hyphens, not {name!r}",
    )
    return repo / IDEAS_DIR / f"{name}.yaml"


def read_record(path: Path) -> Record:
    return parse_record(path.read_text(), str(path))


def write_record(path: Path, record: Record) -> None:
    content = {"plan": plan_dict(record.plan), "note": record.note, "result": record.result}
    text = yaml.dump(content, Dumper=BlockDumper, sort_keys=False, allow_unicode=True, width=100)
    write_atomically(path, text)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if done.returncode != 0:
        raise ValueError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def first_committed(repo: Path, path: Path) -> tuple[str, Record]:
    """The first commit that added `path`, and the record it added."""
    relative = path.relative_to(repo).as_posix()
    require(
        git(repo, "rev-parse", "--is-shallow-repository").strip() == "false",
        f"this clone is shallow, so the first commit of {relative} cannot be known",
    )
    log: Sequence[str] = git(
        repo,
        "log",
        "--full-history",
        "--date-order",
        "--no-renames",
        "--diff-filter=A",
        "--format=%H",
        "--",
        relative,
    ).split()
    require(
        bool(log),
        f"{relative} was never committed: commit it after start and before any scored run",
    )
    first = log[-1]
    text = git(repo, "show", f"{first}:{relative}")
    return first, parse_record(text, f"{relative} at {first[:8]}")
