"""Changes one value in the text of a TOML config, leaving every other byte as it was."""

import copy
import json
import re
import tomllib
from typing import Any

# A quoted string, an array (which may span lines) or a bare number or boolean.
VALUE_PATTERN = r'"(?:[^"\\\n]|\\.)*"|\[[^\[\]]*\]|[^\s#]+'


def toml_leaves(table: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Every value of a parsed TOML file by dotted path. The tables of an array are
    named by their `name` (`thrusters.nozzles.L_FL.max_force_n`); an array of tables
    without names (an obstacle's `pieces`) is one value."""
    leaves: dict[str, Any] = {}
    for key, value in table.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            leaves.update(toml_leaves(value, f"{path}."))
        elif isinstance(value, list) and value and "name" in _first_table(value):
            for entry in value:
                leaves.update(toml_leaves(entry, f"{path}.{entry['name']}."))
        else:
            leaves[path] = value
    return leaves


def _first_table(values: list[Any]) -> dict[str, Any]:
    """The first item of an array if it is a table, else an empty one."""
    return values[0] if isinstance(values[0], dict) else {}


def set_toml_value(text: str, path: str, value: object) -> str:
    """`text` with the value at `path` (as `toml_leaves` names it) set to `value`; the
    same text if it already holds it. Raises ValueError if there is no such value or
    the text cannot be changed there."""
    before = tomllib.loads(text)
    leaves = toml_leaves(before)
    if path not in leaves:
        raise ValueError(f"`{path}` is not a value of this TOML text")
    if type(leaves[path]) is type(value) and leaves[path] == value:
        return text
    start, end = table_span(text, before, path)
    key = path.rpartition(".")[2]
    pattern = re.compile(rf"^({re.escape(key)}[ \t]*=[ \t]*)(?:{VALUE_PATTERN})", re.MULTILINE)
    table, count = pattern.subn(lambda match: match[1] + toml_literal(value), text[start:end])
    changed = text[:start] + table + text[end:]
    if count != 1 or toml_leaves(tomllib.loads(changed)) != {**copy.deepcopy(leaves), path: value}:
        raise ValueError(f"cannot change `{path}` in this TOML text")
    return changed


def table_span(text: str, parsed: dict[str, Any], path: str) -> tuple[int, int]:
    """Where the table holding `path` starts and ends in `text`. A header counts only at
    the start of a line, so one quoted in a comment is passed over."""
    parts = path.split(".")[:-1]
    header, index = rf"\[{re.escape('.'.join(parts))}\]", 0
    for length in range(1, len(parts)):
        node: Any = parsed
        for part in parts[:length]:
            node = node[part]
        if isinstance(node, list):
            index = [entry["name"] for entry in node].index(parts[length])
            header = rf"\[\[{re.escape('.'.join(parts[:length]))}\]\]"
            break
    headers = list(re.finditer(rf"^{header}[ \t]*(?:#.*)?$", text, re.MULTILINE))
    if len(headers) <= index:
        raise ValueError(f"cannot find the table of `{path}` in this TOML text")
    start = headers[index].end()
    following = re.compile(r"^\[", re.MULTILINE).search(text, start)
    return start, len(text) if following is None else following.start()


def toml_literal(value: object) -> str:
    """`value` as TOML writes it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return f"[{', '.join(toml_literal(item) for item in value)}]"
    return repr(value)
