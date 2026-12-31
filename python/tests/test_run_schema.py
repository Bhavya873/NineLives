"""The tables' schema against the AWS Glue table definition (docs/run-analysis.md). The
infrastructure that defines the Glue tables is expected in `infra/glue_tables.json`, as
`{"runs": [{"Name": ..., "Type": ...}], "samples": [...]}`."""

import json

import pytest

from ninelives.run_schema import TABLES, arrow_schema, glue_differences
from ninelives.sim_config import REPO_ROOT

INFRA = REPO_ROOT / "infra"


def definition() -> dict[str, list[dict[str, str]]]:
    return {
        table: [{"Name": name, "Type": kind} for name, kind in columns]
        for table, columns in TABLES.items()
    }


def test_the_glue_tables_match_the_parquet_schema():
    if not INFRA.is_dir():
        pytest.skip("infra/ does not exist yet, so there is no Glue table to compare")

    assert glue_differences(json.loads((INFRA / "glue_tables.json").read_text())) == []


def test_a_matching_definition_has_no_differences():
    assert glue_differences(definition()) == []


def test_a_changed_type_a_moved_column_and_a_missing_table_are_reported():
    changed = definition()
    changed["runs"][1] = {"Name": "seed", "Type": "int"}
    moved = definition()
    moved["samples"].reverse()
    missing = definition()
    del missing["samples"]

    assert "('seed', 'int')" in glue_differences(changed)[0]
    assert glue_differences(moved) == ["samples: the columns are in another order"]
    assert glue_differences(missing) == ["table samples is in only one of them"]


@pytest.mark.parametrize("table", TABLES)
def test_every_column_has_a_parquet_type_and_one_name(table):
    names = arrow_schema(table).names

    assert names == [name for name, _ in TABLES[table]]
    assert len(set(names)) == len(names)
