"""Checked Part Studio edits. All operations run in one main-thread dispatch."""
from contextlib import contextmanager
from copy import deepcopy
import json

from freeshape import document, plugins
from lib_gab import ToolError

from . import assertions, profiles, verification as V

OPERATIONS = {
    "feature/profile_solid": ("profile",),
    "feature/set_extrusion_depth": ("feature_id", "depth_mm"),
    "feature/set_variable": ("feature_id", "expression"),
    "feature/add_variable": ("name", "expression"),
    "sketch/add_rectangle": ("plane", "width_mm", "height_mm"),
    "sketch/add_circle": ("plane", "center_x_mm", "center_y_mm", "diameter_mm"),
    "feature/add_extrusion": ("sketch_id", "depth"),
    "feature/add_through_hole": ("sketch_id", "diameter_mm"),
    "feature/extrude_into_part": ("sketch_id", "depth", "operation", "part_id"),
}
REQUIRED = {"document_id", "if_revision", "operation", "args"}
OPTIONS = {"expect", "delta", "compact", "fields"}


def validate_step(step):
    name = step.get("operation")
    args = step.get("args")
    if not isinstance(name, str) or name not in OPERATIONS:
        raise ToolError("Unsupported operation.")
    if not isinstance(args, dict) or set(args) != set(OPERATIONS[name]):
        raise ToolError(f"Expected {OPERATIONS[name]} for {name}.")
    for key, value in args.items():
        if key == "profile":
            profiles.validate(value)
            continue
        if key == "plane":
            valid = value in ("Top", "Front", "Right")
        elif key == "operation":
            valid = value in ("add", "remove")
        elif key.startswith("center_"):
            valid = assertions.number(value) and abs(value) <= 1e9
        elif key.endswith("_mm") or (key == "depth" and not isinstance(value, str)):
            valid = assertions.number(value) and 0 < value <= 1e9
        elif key == "name":
            valid = (isinstance(value, str) and bool(value) and not value[0].isdigit()
                     and value.replace("_", "a").isalnum())
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if not valid:
            raise ToolError(f"Invalid argument {key}.")
    if "expect" in step:
        assertions.validate(step["expect"])
    for key in ("delta", "compact"):
        if key in step and type(step[key]) is not bool:
            raise ToolError(f"Expected boolean {key}.")
    if "fields" in step:
        if set(V.strings(step["fields"], "fields")) - {"parts", "features", "measurements"}:
            raise ToolError("Unknown result field.")


@contextmanager
def isolated(doc):
    if any(f["type"].startswith("plugin:") or f["type"] == "derived" for f in doc.features):
        raise ToolError("UNSUPPORTED: speculative replay excludes linked and plugin features.")
    scratch = document.Document()
    for key in ("uid", "features", "configs", "part_overrides", "hidden_parts", "hidden_features",
                "folders", "plane_sizes", "rollback", "part_aliases", "_counter", "units", "name"):
        setattr(scratch, key, deepcopy(getattr(doc, key)))
    progress, current = document.PROGRESS, plugins.CURRENT_DOC[0]
    try:
        document.PROGRESS = None
        yield scratch
    finally:
        plugins.CURRENT_DOC[0] = current
        document.PROGRESS = progress


def execute(doc, name, args):
    from . import tools
    actions = {
        "feature/profile_solid": profiles.build,
        "feature/set_extrusion_depth": tools._depth,
        "feature/set_variable": tools._set_variable,
        "feature/add_variable": tools._variable,
        "sketch/add_rectangle": tools._rectangle,
        "sketch/add_circle": tools._circle,
        "feature/add_extrusion": tools._extrusion,
        "feature/add_through_hole": tools._through_hole,
        "feature/extrude_into_part": tools._extrude_into_part,
    }
    return actions[name](doc, **args)


class EditError(ToolError):
    def __init__(self, reason, detail):
        self.detail = detail
        super().__init__(f"{detail['code']}: {reason} | " +
                         json.dumps(detail, allow_nan=False, separators=(",", ":")))


def fail(doc, request, code, mutation, reason, **values):
    args = request.get("args")
    target = args.get("feature_id") if isinstance(args, dict) else None
    target = target if isinstance(target, str) else None
    operation = request.get("operation")
    detail = dict(code=code, operation=operation if isinstance(operation, str) else None, mutation=mutation,
                  predicate="operation", expected="success", actual=str(reason), units=None,
                  tolerance=None, target_id=target or doc.uid, feature_ids=[target] if target else [],
                  revision=V.revision(doc), document_id=doc.uid,
                  next_action="Inspect the active document and refresh IDs before retrying.")
    detail.update(values)
    raise EditError(reason, detail)


def apply(window, request):
    from . import tools
    doc = tools._document(window)
    mutation = "rejected"
    revision = V.revision(doc)
    code = "INVALID_ARGUMENT"
    try:
        if not REQUIRED <= request.keys() <= REQUIRED | OPTIONS:
            raise ToolError("Provide document_id, if_revision, operation and args.")
        if not all(isinstance(request[key], str) and request[key] for key in ("if_revision", "document_id")):
            raise ToolError("Expected a document ID and revision.")
        validate_step(request)
        name, args = request["operation"], request["args"]
        if doc.uid != request["document_id"] or revision != request["if_revision"]:
            fail(doc, request, "STALE_REVISION", mutation, "Document or revision changed.",
                 predicate="if_revision", expected=request["if_revision"], actual=revision)
        code = "BUSY"
        tools._require_idle(window)
        code = "REBUILD_FAILED"
        expect = request.get("expect", {})
        metrics = sorted({key for row in expect.get("parts", []) for key in row if key in V.METRICS})
        before = V.measure(doc, metrics=metrics or None)
        with isolated(doc) as scratch:
            scratch.rebuild()
            output = execute(scratch, name, args)
            after = V.measure(scratch, metrics=metrics or None)
            diff = assertions.delta(before, after)
            if diff["new_errors"]:
                fail(doc, request, "REBUILD_FAILED", mutation, "Downstream rebuild failed.",
                     feature_ids=list(diff["new_errors"]), actual=diff["new_errors"])
            mismatch = next(assertions.failures(expect, before, after), None)
            if mismatch:
                fail(doc, request, "EXPECTATION_FAILED", mutation, "Candidate failed a check.",
                     feature_ids=[output["feature_id"]], **mismatch)
            if window.doc is not doc or V.revision(doc) != revision:
                fail(doc, request, "STALE_REVISION", mutation, "Refresh the active document.")
            tools._require_idle(window)
            if doc.features == scratch.features and doc.rollback == scratch.rollback:
                mutation = "unchanged"
                after = before
            else:
                mutation = "unknown"
                feature = deepcopy(scratch.feature(output["feature_id"]))
                if len(scratch.features) == len(doc.features):
                    doc.replace_feature(feature)
                else:
                    doc._counter = scratch._counter
                    if name == "feature/profile_solid":
                        added = deepcopy(scratch.features[len(doc.features):])
                        doc.insert_features(added, doc.insert_index())
                    else:
                        doc.add_feature(feature, doc.insert_index())
                mutation = "committed"
                code = "POST_COMMIT_FAILED"
                live = V.measure(doc, metrics=metrics or None)
                # Compare independent kernel runs with measurement tolerances.
                checks = {"part_count": after["part_count"], "parts": after["parts"]}
                if (doc.features != scratch.features or any(assertions.failures(checks, before, live))
                        or any(assertions.failures(expect, before, live))
                        or live["errors"] != after["errors"] or doc.rollback != scratch.rollback):
                    fail(doc, request, "COMMIT_MISMATCH", mutation, "Inspect the committed model.")
                after = live
                diff = assertions.delta(before, live)
        result = dict(document_id=doc.uid, revision=after["revision"], mutation=mutation,
                      errors=after["errors"], warnings=after["warnings"], **output)
        if request.get("delta"):
            result["delta"] = diff
        for field in request.get("fields", [] if request.get("compact") else ["measurements"]):
            result[field] = after if field == "measurements" else tools._inspect(window)[field]
        return result
    except EditError:
        raise
    except Exception as exc:
        if str(exc).startswith(("MEASUREMENT_FAILED", "UNSUPPORTED")):
            code = str(exc).split()[0].rstrip(":")
        failed_id = str(exc).partition(":")[0]
        if code == "REBUILD_FAILED" and doc.feature(failed_id):
            fail(doc, request, code, mutation, str(exc), feature_ids=[failed_id])
        fail(doc, request, code, mutation, str(exc))


def object_schema(properties, required=()):
    return dict(type="object", properties=properties, required=list(required), additionalProperties=False)


def expectation_schema():
    def predicate(key):
        if key in assertions.FLAGS:
            return {"type": "boolean"}
        if key in assertions.COUNTS:
            return {"type": "integer", "minimum": 0}
        if key in assertions.VECTORS:
            return dict(type="array", minItems=3, maxItems=3, items={"type": "number"})
        bounds = object_schema({k: {"type": "number"} for k in ("min", "max")})
        return {"anyOf": [{"type": "number"}, dict(bounds, minProperties=1)]}

    part = {k: predicate(k) for k in sorted(assertions.PART_KEYS)}
    part["part_id"] = {"type": "string"}
    fields = {k: predicate(k) for k in sorted(assertions.TOTAL_KEYS)}
    fields["parts"] = dict(type="array", minItems=1, maxItems=128,
                           items=object_schema(part, ["part_id"]))
    fields["tolerance"] = object_schema({k: {"type": "number", "minimum": 0}
                                         for k in assertions.DEFAULTS})
    return object_schema(fields)


def argument_schema(key):
    if key == "profile":
        return profiles.schema()
    if key in ("plane", "operation"):
        choices = ["Top", "Front", "Right"] if key == "plane" else ["add", "remove"]
        return {"type": "string", "enum": choices}
    if key == "depth":
        return {"type": ["string", "number"]}
    if key.endswith("_mm"):
        return {"type": "number"}
    return {"type": "string", "minLength": 1}


def schema():
    fields = dict(document_id={"type": "string"}, if_revision={"type": "string"},
                  operation={"type": "string", "enum": list(OPERATIONS)},
                  args={"type": "object"}, expect=expectation_schema(),
                  compact={"type": "boolean"}, delta={"type": "boolean"},
                  fields={"type": "array", "items": {"enum": ["measurements", "parts", "features"]}})
    result = object_schema(fields, sorted(REQUIRED))
    result["oneOf"] = [
        {"properties": {"operation": {"const": name},
                        "args": object_schema({k: argument_schema(k) for k in keys}, keys)}}
        for name, keys in OPERATIONS.items()]
    return result
