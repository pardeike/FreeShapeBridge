"""Evaluate bounded variable sweeps on fresh, unregistered Part Studios."""
from contextlib import contextmanager
from time import monotonic

from freeshape import kernel as K

from lib_gab import ToolError

from . import assertions, checked, verification as V

LIMIT = 16


def schema():
    text = {"type": "string", "minLength": 1}
    case = checked.object_schema(dict(
        name=text, configuration=text, expect=checked.expectation_schema(),
        metrics=dict(type="array", minItems=1, uniqueItems=True, items={"enum": list(V.METRICS)}),
        overrides=dict(type="object", minProperties=1, maxProperties=32, additionalProperties=text)),
        ["name", "overrides"])
    return checked.object_schema(dict(document_id=text, if_revision=text,
        cases=dict(type="array", minItems=1, maxItems=LIMIT, items=case)),
        ["document_id", "if_revision", "cases"])


def validate(cases):
    if not isinstance(cases, list) or not 1 <= len(cases) <= LIMIT:
        raise ToolError(f"Provide 1 to {LIMIT} cases.")
    names = set()
    for case in cases:
        if not isinstance(case, dict) or case.keys() - {"name", "overrides", "configuration", "expect", "metrics"}:
            raise ToolError("Invalid trial fields.")
        name = case.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ToolError("Use distinct case names.")
        names.add(name)
        overrides = case.get("overrides")
        if not isinstance(overrides, dict) or not 1 <= len(overrides) <= 32:
            raise ToolError("Provide 1 to 32 variable overrides.")
        if not all(isinstance(s, str) and s.strip() for s in (*overrides, *overrides.values())):
            raise ToolError("Use variable IDs and nonempty expression strings.")
        if "configuration" in case and not isinstance(case["configuration"], str):
            raise ToolError("Expected a configuration name.")
        if "metrics" in case and set(V.strings(case["metrics"], "metrics")) - set(V.METRICS):
            raise ToolError("Unsupported metric.")
        if "expect" in case:
            assertions.validate(case["expect"])


@contextmanager
def _trial_caches():
    # Keep speculative shapes out of the main-thread kernel caches. Never
    # swap the STEP import cache shared with the background file reader.
    saved = {k: getattr(K, k) for k in ("_VOLUME_CACHE", "_FACE_INFO", "_ADJ_CACHE",
                                       "_ROD_CACHE", "_FONT_CACHE") if hasattr(K, k)}
    try:
        for key, cache in saved.items():
            setattr(K, key, type(cache)())
        yield
    finally:
        for key, cache in saved.items():
            setattr(K, key, cache)


def run_case(doc, case, baseline):
    with checked.isolated(doc) as scratch:
        if "configuration" in case:
            if case["configuration"] not in scratch.config_names():
                raise ToolError("Unknown configuration.")
            if case["configuration"] != doc.active_config():
                scratch.configs["active"] = scratch.config_names().index(case["configuration"])
                scratch.rebuild()
                baseline = V.measure(scratch)
        row = scratch._config_row()
        names = set()
        for fid, expr in case["overrides"].items():
            index = scratch.feature_index(fid)
            if index is None or index >= scratch.active_count():
                raise ToolError(f"Inactive or missing variable {fid}.")
            feature = scratch.features[index]
            effective = scratch._configured(feature, row)
            if feature["type"] != "variable" or effective.get("suppressed"):
                raise ToolError(f"Select an active variable at {fid}.")
            name = feature["params"]["name"].strip().lstrip("#")
            if name in names or (row and row.get("vars", {}).get(name) not in (None, "")):
                raise ToolError(f"Conflicting assignment to {name}.")
            names.add(name)
            feature["params"]["expr"] = expr
        scratch.rebuild()
        expect = case.get("expect", {})
        metrics = set(case.get("metrics", []))
        for part in expect.get("parts", []):
            metrics.update(part.keys() & set(V.METRICS))
        measured = V.measure(scratch, metrics=sorted(metrics) or None)
        del measured["revision"]  # a trial never produces a revision usable for edits
        failed = list(assertions.failures(expect, baseline, measured))
        variables = dict(scratch.state.vars)
        if not all(map(assertions.number, variables.values())):
            raise ToolError("Nonfinite variable result.")
        old = baseline["errors"].items()
        new = measured["errors"].items()
        return dict(name=case["name"], passed=not failed and not (new - old), variables=variables,
                    existing_errors=dict(old & new), new_errors=dict(new - old),
                    measurements=measured, errors=dict(scratch.errors), failures=failed)


def probe(window, args, cancelled=None):
    from . import tools
    if set(args) != {"document_id", "if_revision", "cases"}:
        raise ToolError("Provide document_id, if_revision and cases.")
    validate(args["cases"])
    doc = tools._document(window)
    tools._require_edit(window, doc, args["document_id"])
    if V.revision(doc) != args["if_revision"]:
        raise ToolError("STALE_REVISION: inspect the studio again.")
    baseline = V.measure(doc)
    deadline = monotonic() + 5
    results = []
    for case in args["cases"]:
        if (cancelled and cancelled()) or monotonic() > deadline:
            raise ToolError("CANCELLED: trial stopped between cases. Try fewer cases.")
        try:
            with _trial_caches():
                results.append(run_case(doc, case, baseline))
        except Exception as exc:
            results.append(dict(name=case["name"], passed=False, reason=str(exc)))
    if window.doc is not doc or V.revision(doc) != baseline["revision"]:
        raise ToolError("STATE_CHANGED: inspect the current studio before continuing.")
    return dict(document_id=doc.uid, revision=baseline["revision"], cases=results,
                all_passed=all(case["passed"] for case in results))
