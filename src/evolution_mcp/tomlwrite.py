"""Minimal TOML writer for this project's config shape.

Top-level tables (``[general]``, ``[agent]`` with sub-tables, ``[tray]``,
``[priority]``) and arrays of tables (``[[accounts]]``, ``[[rules]]``) whose
values are strings, numbers, booleans or lists of those.
"""

from __future__ import annotations

import json
import re

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE.match(k) else json.dumps(k)


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    raise TypeError(f"Unsupported value in config: {v!r}")


def _table(name: str, data: dict, out: list[str], header: str = "[{}]") -> None:
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict) and v is not None}
    subtables = {k: v for k, v in data.items() if isinstance(v, dict)}
    if scalars or not subtables:
        out.append(header.format(name))
        out.extend(f"{_key(k)} = {_value(v)}" for k, v in scalars.items())
        out.append("")
    for k, v in subtables.items():
        _table(f"{name}.{_key(k)}", v, out)


def dumps(data: dict) -> str:
    out: list[str] = []
    for k, v in data.items():
        if isinstance(v, dict):
            _table(_key(k), v, out)
    for k, v in data.items():
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            for entry in v:
                _table(_key(k), entry, out, header="[[{}]]")
    return "\n".join(out).rstrip() + "\n"
