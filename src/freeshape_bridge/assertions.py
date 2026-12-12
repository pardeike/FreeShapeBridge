"""Checked-edit predicates over plain measurement dictionaries."""
from math import isfinite

from lib_gab import ToolError

DEFAULTS = {"length_mm": .001, "area_mm2": .001, "volume_mm3": .01, "relative": 1e-6}
VECTORS = {"extent_mm", "min_mm", "max_mm", "center_mm"}
COUNTS = {"solid_count", "part_count", "face_count", "edge_count"}
FLAGS = {"valid", "closed", "no_new_errors"}
SCALARS = {"area_mm2", "volume_mm3", "volume_change_mm3"}
PART_KEYS = VECTORS | SCALARS | {"solid_count", "face_count", "edge_count", "valid", "closed"}
TOTAL_KEYS = {"part_count", "solid_count", "volume_mm3", "volume_change_mm3", "no_new_errors"}


def number(x):
    return type(x) in (int, float) and abs(x) <= 1e308 and isfinite(x)


def validate_value(key, value):
    if key in FLAGS:
        valid = type(value) is bool
    elif key in COUNTS:
        valid = type(value) is int and 0 <= value <= 2**53
    elif key in VECTORS:
        valid = isinstance(value, list) and len(value) == 3 and all(map(number, value))
    elif isinstance(value, dict):
        valid = (bool(value) and value.keys() <= {"min", "max"} and all(map(number, value.values()))
                 and value.get("min", -1e308) <= value.get("max", 1e308))
    else:
        valid = number(value)
    if not valid:
        raise ToolError(f"Invalid predicate {key}.")


def validate(expect):
    if not isinstance(expect, dict) or not expect.keys() - {"tolerance"}:
        raise ToolError("Provide at least one expectation.")
    tolerance = expect.get("tolerance", {})
    if (not isinstance(tolerance, dict) or tolerance.keys() - DEFAULTS.keys()
            or any(not number(v) or v < 0 for v in tolerance.values())):
        raise ToolError("Invalid tolerance.")
    if "parts" in expect:
        parts = expect["parts"]
        if not isinstance(parts, list) or not 1 <= len(parts) <= 128:
            raise ToolError("Provide 1 to 128 part checks.")
        seen = set()
        for row in parts:
            pid = row.get("part_id") if isinstance(row, dict) else None
            if (not isinstance(pid, str) or not pid or pid in seen or len(row) < 2
                    or row.keys() - PART_KEYS - {"part_id"}):
                raise ToolError("Provide distinct part IDs with supported predicates.")
            seen.add(pid)
            for key in row.keys() - {"part_id"}:
                validate_value(key, row[key])
    for key in expect.keys() - {"parts", "tolerance"}:
        if key not in TOTAL_KEYS:
            raise ToolError(f"Unknown expectation {key}.")
        validate_value(key, expect[key])


def failures(expect, before, after):
    tolerance = DEFAULTS | expect.get("tolerance", {})
    old = {p["part_id"]: p for p in before["parts"]}
    new = {p["part_id"]: p for p in after["parts"]}
    targets = [(after["document_id"], expect, before, after)]
    for row in expect.get("parts", []):
        pid = row["part_id"]
        targets.append((pid, row, old.get(pid, {}), new.get(pid, {})))
    for target, checks, prior, current in targets:
        for key, wanted in checks.items():
            if key in ("parts", "part_id", "tolerance"):
                continue
            actual = current.get(key)
            if key == "volume_change_mm3" and "volume_mm3" in current and "volume_mm3" in prior:
                actual = current["volume_mm3"] - prior["volume_mm3"]
            if key == "no_new_errors":
                actual = not (after["errors"].items() - before["errors"].items())
            unit = "count" if key in COUNTS else "boolean"
            tol = 0
            if key in SCALARS or key in VECTORS:
                unit = "mm" if key in VECTORS else "mm2" if key == "area_mm2" else "mm3"
                absolute = tolerance[{"mm": "length_mm", "mm2": "area_mm2", "mm3": "volume_mm3"}[unit]]
                def limit(v):
                    return max(absolute, tolerance["relative"] * abs(v))
                if isinstance(wanted, dict):
                    tol = {k: limit(v) for k, v in wanted.items()}
                    ok = actual is not None and all(
                        actual >= v - tol[k] if k == "min" else actual <= v + tol[k]
                        for k, v in wanted.items())
                elif key in VECTORS:
                    tol = list(map(limit, wanted))
                    ok = actual is not None and all(abs(a-b) <= t for a,b,t in zip(actual, wanted, tol))
                else:
                    tol = limit(wanted)
                    ok = actual is not None and abs(actual-wanted) <= tol
            else:
                ok = actual == wanted
            if not ok:
                yield dict(predicate=key, target_id=target, expected=wanted, actual=actual,
                           units=unit, tolerance=tol)


def delta(before, after):
    old = {p["part_id"]: p for p in before["parts"]}
    new = {p["part_id"]: p for p in after["parts"]}
    changed = []
    for pid in sorted(old.keys() & new.keys()):
        changes = {}
        for key, value in new[pid].items():
            previous = old[pid][key]
            if value == previous:
                continue
            if type(value) is bool:
                changes[key] = {"before": previous, "after": value}
            elif isinstance(value, list):
                changes[key] = [a-b for a,b in zip(value, previous)]
            else:
                changes[key] = value - previous
        if changes:
            changed.append(dict(part_id=pid, **changes))
    a, b = before["errors"].items(), after["errors"].items()
    return dict(added=sorted(new.keys()-old.keys()), removed=sorted(old.keys()-new.keys()),
                changed=changed, new_errors=dict(b-a), resolved_errors=dict(a-b),
                existing_errors=dict(a & b), warnings=after["warnings"],
                geometry_equality="not_checked")
