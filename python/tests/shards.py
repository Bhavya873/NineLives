"""Deals the test files over GitHub's pytest jobs, each file to exactly one:

    python python/tests/shards.py 2/4    # the files of the second of four shards

The slowest files are dealt first, each to the shard with the least work so far.
"""

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).parent
# Seconds on GitHub's runner (run 53029397940), for the files above 4 s; any other counts as 1.
# They only balance the shards: a file that is missing here still runs.
SECONDS = {
    "test_run_tables.py": 48,
    "test_safety_checks.py": 41,
    "test_compare_cars.py": 34,
    "test_run_tracking.py": 28,
    "test_mujoco_courses.py": 28,
    "test_flight_check.py": 28,
    "test_recording.py": 27,
    "test_measure_speed.py": 25,
    "test_mujoco_batch.py": 22,
    "test_promote.py": 20,
    "test_measure_update.py": 19,
    "test_check_script.py": 18,
    "test_play_moments.py": 17,
    "test_saved_settings.py": 15,
    "test_promote_play.py": 11,
    "test_model_registry.py": 10,
    "test_run_trial.py": 10,
    "test_train.py": 9,
    "test_pull_moments.py": 6,
    "test_training_setup.py": 5,
    # Not yet timed there: seconds on the development Mac (M1 Pro).
    "test_run_list.py": 62,
    "test_landings_unchanged.py": 22,
    "test_failure_causes.py": 12,
    "test_planted_faults.py": 8,
    "test_situations.py": 6,
    "test_backup.py": 17,
    "test_broken_car.py": 7,
    "test_install_script.py": 22,
}


def seconds(file: Path) -> int:
    return SECONDS.get(file.name, 1)


def deal(files: list[Path], count: int) -> list[list[Path]]:
    """`files` in `count` groups of about the same time, in the same way on every machine."""
    shards: list[list[Path]] = [[] for _ in range(count)]
    for file in sorted(files, key=lambda file: (-seconds(file), file.name)):
        least = min(range(count), key=lambda shard: sum(map(seconds, shards[shard])))
        shards[least].append(file)
    return [sorted(shard) for shard in shards]


def main(argument: str) -> None:
    number, _, count = argument.partition("/")
    if not (number.isdecimal() and count.isdecimal() and 1 <= int(number) <= int(count)):
        sys.exit(f"a shard is written like 2/4, not {argument!r}")
    for file in deal(list(TESTS_DIR.glob("test_*.py")), int(count))[int(number) - 1]:
        print(f"python/tests/{file.name}")


if __name__ == "__main__":
    main(sys.argv[1])
