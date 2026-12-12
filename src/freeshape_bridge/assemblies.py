"""Assembly tools backed by FreeShape's link resolver and mate solver."""

from copy import deepcopy
from hashlib import sha256
from math import radians
import json
from pathlib import Path
from uuid import uuid4

from freeshape import kernel as K
from freeshape.assembly import AssemblyDoc, frame_from_json, rot_about, transform_frame, translation
from lib_gab import ToolError

from .files import linked_path, studio_link_lookup, supports_guarded_open, workspace_file, workspace_guard


def active(window):
    if not isinstance(window.doc, AssemblyDoc):
        raise ToolError("Open an Assembly in FreeShape.")
    return window.doc


def revision(doc):
    if not hasattr(doc, "_bridge_session"):
        doc._bridge_session = uuid4().hex
    # The native snapshot omits resolved links. A source rebuild can replace
    # their geometry without changing any instance, mate or placement.
    links = [(iid, hash(part.shape)) for iid, part in sorted(doc.parts.items())]
    state = json.dumps([links, doc.errors], sort_keys=True)
    return sha256((doc._bridge_session + doc._snapshot() + state).encode()).hexdigest()


def require_revision(doc, expected):
    if revision(doc) != expected:
        raise ToolError("The assembly changed. Inspect it again before editing.")


def describe(window):
    doc = active(window)
    return {
        "document_id": doc.uid,
        "name": doc.name,
        "revision": revision(doc),
        "dirty": doc.dirty,
        "instances": [
            {"id": instance["id"], "name": instance["name"],
             "fixed": instance["fixed"], "transform": instance["T"],
             "degrees_of_freedom": doc.instance_dof(instance["id"]),
             "part_id": instance["source"].get("part")}
            for instance in doc.instances
        ],
        "mates": [
            {"id": mate["id"], "type": mate["type"], "name": mate["name"],
             "base_id": mate["a"]["inst"], "moving_id": mate["b"]["inst"]}
            for mate in doc.mates
        ],
        "degrees_of_freedom": doc.dof,
        "bom": doc.bom(),
        "errors": dict(doc.errors),
    }


def open_file(window, filename, *, host=None):
    path = workspace_file(filename, {".fasm"})
    for doc in host.documents() if host else window.docs.values():
        if doc.path and Path(doc.path).resolve() == path:
            if host:
                host.activate(doc)
            else:
                window.tabs.setCurrentIndex(window._tab_index(doc))
            return describe(window)
    try:
        with path.open() as stream:
            data = json.load(stream)
        if supports_guarded_open(host):
            sources = [i["source"] for i in data.get("instances", []) if i["source"].get("kind") == "studio"]
            for source in sources:
                if "path" in source or "relpath" in source:
                    linked_path(source, path, ".fshape")
            if all(source.get("path") or source.get("relpath") for source in sources):
                host.open(path, allow=workspace_guard(path.parent))
                return describe(window)
        lookup = studio_link_lookup(path)
        for instance in data.get("instances", []):
            source = instance["source"]
            if source.get("kind") != "studio":
                continue
            canonical = linked_path(source, path, ".fshape", studio_lookup=lookup)
            source["path"] = str(canonical)
            source["relpath"] = canonical.name
            studio = window.studio_by_uid(None, str(canonical), load=True)
            if studio and window.studio_by_uid(studio.uid, str(canonical), load=True) is not studio:
                raise ToolError("Close the other open copy of the linked Part Studio.")
            if studio:
                source["uid"] = studio.uid
            elif window.studio_by_uid(source.get("uid"), load=False) is not None:
                raise ToolError("The open Part Studio does not match the assembly link path.")
        doc = AssemblyDoc.from_dict(data, str(path), resolver=window._resolve_source)
    except ToolError:
        raise
    except (OSError, ValueError, KeyError, RuntimeError, K.KernelError) as error:
        raise ToolError(f"Could not open the assembly: {error}") from None
    window._open_in_tab(doc)
    return describe(window)


def insert_part(window, doc, filename, part_id, revision):
    require_revision(doc, revision)
    path = workspace_file(filename, {".fshape"})
    studio = window.studio_by_uid(None, str(path), load=True)
    if studio is None or not isinstance(part_id, str) or part_id not in studio.state.parts:
        raise ToolError("Select a current part ID from the linked Part Studio.")
    if window.studio_by_uid(studio.uid, str(path), load=True) is not studio:
        raise ToolError("Close the other open copy of this Part Studio before linking the part.")
    source = {"kind": "studio", "uid": studio.uid, "part": part_id,
              "path": str(path), "studio_name": studio.name}
    config = studio.active_config()
    if config:
        source["config"] = config
    return {"instance_id": doc.insert(source)}


def fasten_origins(doc, base_id, moving_id, revision):
    require_revision(doc, revision)
    base = doc.instance(base_id)
    moving = doc.instance(moving_id)
    if base is None or moving is None or base is moving or not base["fixed"] or moving["fixed"]:
        raise ToolError("Select a fixed base and a distinct, unfixed moving instance.")
    if any(i not in doc.parts or i in doc.errors for i in (base_id, moving_id)):
        raise ToolError("Both instances must have resolved geometry.")
    if moving.get("sub") or any(moving_id in {mate["a"]["inst"], mate["b"]["inst"]} for mate in doc.mates):
        raise ToolError("Select an unmated moving part outside any subassembly.")
    frame = {"o": [0, 0, 0], "z": [0, 0, 1], "x": [1, 0, 0]}
    mate = doc.make_mate("fastened")
    mate.update(a={"inst": base_id, "frame": frame},
                b={"inst": moving_id, "frame": deepcopy(frame)}, flip=True)
    doc.add_mate(mate)
    return {"mate_id": mate["id"]}



def undo(doc, revision):
    require_revision(doc, revision)
    if not doc.can_undo():
        raise ToolError("This assembly has no edits to undo.")
    doc.undo()
    return {}


def _mate_for_motion(doc, mate_id, kind, revision):
    require_revision(doc, revision)
    mate = doc.mate(mate_id)
    if (mate is None or mate["type"] != kind or mate.get("suppressed")
            or mate_id in doc.errors):
        raise ToolError(f"Select an active, solved {kind} mate.")
    ids = [mate[side]["inst"] for side in ("a", "b")]
    if any(i not in doc.parts or i in doc.errors for i in ids):
        raise ToolError("Resolve both linked parts before turning this mate.")
    return mate, ids


def _require_turn(degrees):
    if type(degrees) not in (int, float) or not -360 <= degrees <= 360 or not degrees:
        raise ToolError("Provide a nonzero turn between -360 and 360 degrees.")


def turn_revolute(doc, mate_id, degrees, revision):
    _require_turn(degrees)
    _, ids = _mate_for_motion(doc, mate_id, "revolute", revision)
    if all(doc.instance(i)["fixed"] for i in ids):
        raise ToolError("At least one instance must be free to move.")
    doc.checkpoint()
    doc.turn_mate(mate_id, degrees=degrees)
    return {"mate_id": mate_id}


def turn_revolute_isolated(doc, mate_id, degrees, revision):
    _require_turn(degrees)
    mate, endpoints = _mate_for_motion(doc, mate_id, "revolute", revision)
    return _move_isolated(doc, mate, endpoints,
                          lambda axis, sign: rot_about(axis["z"], radians(sign * degrees), axis["o"]))


def slide_isolated(doc, mate_id, distance_mm, revision):
    if type(distance_mm) not in (int, float) or not -1e9 <= distance_mm <= 1e9 or not distance_mm:
        raise ToolError("Provide a nonzero slide distance between -1e9 and 1e9 mm.")
    mate, endpoints = _mate_for_motion(doc, mate_id, "slider", revision)
    return _move_isolated(doc, mate, endpoints, lambda axis, sign: translation(axis["z"] * sign * distance_mm))


def isolated_placements(doc, mate, endpoints, transform):
    a, b = endpoints
    mate_id = mate["id"]
    if doc.errors or doc.relations or doc.patterns or doc.subs:
        raise ToolError("Isolated motion requires a solved assembly without relations, patterns, or subassemblies.")

    adjacent = {instance["id"]: set() for instance in doc.instances}
    for other in doc._active_mates():
        if other["id"] != mate_id:
            first, second = (other[side]["inst"] for side in ("a", "b"))
            adjacent[first].add(second)
            adjacent[second].add(first)

    def component(start):
        seen = {start}
        pending = [start]
        while pending:
            neighbors = adjacent[pending.pop()] - seen
            pending.extend(neighbors)
            seen.update(neighbors)
        return seen

    left, right = component(a), component(b)
    if b in left:
        raise ToolError("The joint belongs to a closed mate loop. Isolated motion would break its other constraints.")

    fixed = {instance["id"] for instance in doc.instances if instance["fixed"]}
    if left & fixed and right & fixed:
        raise ToolError("Both sides of the joint contain fixed instances.")
    moving, sign = (left, -1) if right & fixed else (right, 1)

    # A common rigid transform preserves every mate within the moving component.
    # Swapping the moving side reverses the relative motion.
    axis = transform_frame(doc.T(a), frame_from_json(mate["a"]["frame"]))
    motion = transform(axis, sign)
    return {iid: (motion @ doc.T(iid)).tolist() for iid in moving}


def _move_isolated(doc, mate, endpoints, transform):
    placements = isolated_placements(doc, mate, endpoints, transform)
    mate_id = mate["id"]
    doc.checkpoint()
    for iid, transform in placements.items():
        doc.instance(iid)["T"] = transform
    doc._update_status()
    doc.notify()
    return {"mate_id": mate_id}


def validate_save(window, doc, expected, owner=None):
    require_revision(doc, expected)
    if doc.errors:
        raise ToolError("Resolve assembly errors before saving through the bridge.")
    if owner is None:
        if not doc.path:
            raise ToolError("Save this assembly in FreeShape first.")
        owner = workspace_file(Path(doc.path).name, {".fasm"})
    for instance in doc.instances:
        source = instance["source"]
        if source.get("kind") == "studio":
            path = linked_path({"path": source.get("path")}, owner, ".fshape")
            studio = window.studio_by_uid(None, str(path), load=True)
            if not path.is_file() or studio is None or studio.dirty:
                raise ToolError("Save the linked Part Studios before saving the assembly.")
    for subassembly in doc.subs:
        linked_path(subassembly["source"], owner, ".fasm")
