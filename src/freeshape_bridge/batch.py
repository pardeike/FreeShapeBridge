"""One studio, one dispatch, one native undo step per committed edit."""
from copy import deepcopy
from time import monotonic

from lib_gab import ToolError

from . import checked, verification

LIMIT = 8
REFERENCES = {
    "feature/add_extrusion": ("sketch_id", ("sketch/add_rectangle", "sketch/add_circle")),
    "feature/add_through_hole": ("sketch_id", ("sketch/add_circle",)),
    "feature/extrude_into_part": ("sketch_id", ("sketch/add_rectangle", "sketch/add_circle")),
    "feature/set_extrusion_depth": ("feature_id", ("feature/add_extrusion", "feature/extrude_into_part")),
    "feature/set_variable": ("feature_id", ("feature/add_variable",)),
}


def schema():
    step = checked.schema()
    for key in ("document_id", "if_revision", "compact", "fields", "delta"):
        del step["properties"][key]
    step["required"] = ["operation", "args"]
    for variant in step["oneOf"]:
        properties = variant["properties"]["args"]["properties"]
        operation = variant["properties"]["operation"]["const"]
        if operation in REFERENCES:
            key, _ = REFERENCES[operation]
            ref = checked.object_schema({"from_step": dict(type="integer", minimum=0, maximum=LIMIT-2)},
                                        ["from_step"])
            properties[key] = {"anyOf": [properties[key], ref]}
    return checked.object_schema(dict(document_id={"type": "string"}, if_revision={"type": "string"},
                                      steps=dict(type="array", minItems=1, maxItems=LIMIT, items=step)),
                                 ["document_id", "if_revision", "steps"])


def preflight(steps):
    if not isinstance(steps, list) or not 1 <= len(steps) <= LIMIT:
        raise ToolError(f"Provide 1 to {LIMIT} batch steps.")
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or step.keys() - {"operation", "args", "expect"}:
            raise ToolError(f"Invalid fields on step {index}.")
        candidate = deepcopy(step)
        args = candidate.get("args")
        key, sources = REFERENCES.get(str(candidate.get("operation")), (None, ()))
        if key and isinstance(args, dict) and isinstance(args.get(key), dict):
            ref = args[key]
            source = ref.get("from_step")
            if (set(ref) != {"from_step"} or type(source) is not int or not 0 <= source < index
                    or steps[source]["operation"] not in sources):
                raise ToolError(f"Step {index} needs a prior source for {key}.")
            args[key] = "pending"
        checked.validate_step(candidate)


def run(window, request):
    from .tools import _document
    if set(request) != {"document_id", "if_revision", "steps"}:
        raise ToolError("Provide document_id, if_revision and steps.")
    steps = request["steps"]
    preflight(steps)
    doc = _document(window)
    revision = request["if_revision"]
    committed = []
    results = []
    deadline = monotonic() + 5
    for index, step in enumerate(steps):
        args = dict(step["args"])
        key, _ = REFERENCES.get(step["operation"], (None, ()))
        if key and isinstance(args.get(key), dict):
            args[key] = results[args[key]["from_step"]]["feature_id"]
        edit = dict(step, args=args, document_id=request["document_id"],
                    if_revision=revision, compact=True, delta=True)
        try:
            if window.doc is not doc or monotonic() > deadline:
                checked.fail(doc, edit, "INTERRUPTED", "rejected", "Studio changed or batch time expired.")
            result = checked.apply(window, edit)
        except checked.EditError as exc:
            detail = exc.detail
            if detail["mutation"] == "committed":
                committed.append(index)
            detail.update(failed_step=index, steps=results, committed=committed,
                          skipped=list(range(index+1, len(steps))),
                          next_action="Inspect the final revision. Resume at the first uncommitted step.")
            raise checked.EditError(f"Batch stopped at step {index}", detail) from exc
        # The envelope owns the document ID. Empty delta entries imply no change.
        del result["document_id"]
        result["delta"] = {k: v for k, v in result["delta"].items() if v and k != "geometry_equality"}
        results.append(result)
        if result["mutation"] == "committed":
            committed.append(index)
        revision = result["revision"]
    return dict(document_id=doc.uid, revision=verification.revision(doc), steps=results,
                committed=committed, skipped=[], atomic=False, geometry_equality="not_checked")
