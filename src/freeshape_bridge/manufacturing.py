"""Native manufacturing features. Only advertise operations the host supports."""
from copy import deepcopy
from math import hypot

from freeshape import features as F, kernel as K, sketch_ops
from freeshape.sketch import Sketch
from lib_gab import ToolError

from . import files, geometry, topology, verification
from .assertions import number


def faces(doc, part_id, ids):
    shape = geometry._part(doc, part_id).shape
    prefix = f"{verification.revision(doc)}/{part_id}/"
    available = {prefix + str(i): face for i, face in enumerate(K.faces(shape))}
    if set(verification.strings(ids, "face IDs")) - available.keys():
        raise ToolError("Refresh geometry/topology for current face IDs on this part.")
    return [available[key] for key in ids]


def face_ref(doc, part_id, face_id):
    face, = faces(doc, part_id, [face_id])
    ref = F.make_ref(part_id, face, "face", doc.state.parts[part_id].shape)
    pid, resolved = F.resolve(doc.state, ref, "face")
    if pid != part_id or not face.IsSame(resolved):
        raise ToolError("Ambiguous face selection.")
    return ref


def insert(doc, kind, **params):
    from .tools import _add_feature
    before = set(doc.state.parts)
    fid = _add_feature(doc, kind, **params)
    return dict(feature_id=fid, revision=verification.revision(doc),
                created_parts=[p for p in doc.state.parts if p not in before])


def import_stl(doc, filename):
    path = files.workspace_file(filename, {".stl"})
    if not path.is_file():
        raise ToolError("Choose an existing workspace STL.")
    try:
        items = K.import_stl(str(path))
        if not items:
            raise ToolError("The mesh contains no importable bodies.")
        brep, meta = K.pack_import(items)
    except (OSError, K.KernelError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return dict(insert(doc, "import", brep=brep, meta=meta, filename=path.name),
                bodies=[dict(solid_count=len(K.solids(s)), valid=K.is_valid(s)) for s, *_ in items])


def fastener(doc, sketch_id, part_id, size, style="simple", fit="normal", nut="none",
             nut_clearance_mm=0):
    from .tools import _part_volume_change
    if not isinstance(sketch_id, str) or sketch_id not in doc.state.sketches:
        raise ToolError("Select an active sketch with points or circle centres.")
    if (not isinstance(size, str) or size not in F.CLEARANCE or size not in F.TAP_DRILL
            or style not in ("simple", "counterbore", "countersink") or fit not in ("close", "normal", "loose")
            or nut not in ("none", "hex", "square") or not number(nut_clearance_mm)
            or not 0 <= nut_clearance_mm <= 5):
        raise ToolError("Check fastener size, head style, fit, nut and pocket clearance.")
    if nut != "none" and size not in (F.HEX_NUT if nut == "hex" else F.SQUARE_NUT):
        raise ToolError("No standard pocket dimensions for this nut size.")
    params = dict(sketch=sketch_id, scope=[part_id], standard="clearance", size=size,
                  style=style, fit=fit, nut=nut, nut_clearance=nut_clearance_mm, end="through")
    result = insert(doc, "hole", validate_state=_part_volume_change(doc, part_id, "remove"), **params)
    result["diameter_mm"] = F.hole_dims(params)[0]
    if nut != "none":
        _, width, thickness = F.nut_dims(params)
        result.update(pocket_width_mm=width, pocket_depth_mm=thickness)
    return result


def thread(doc, part_id, face_id, size, left_hand=False, length_mm=None, **options):
    if not isinstance(size, str) or size not in K.ISO_PITCH or type(left_hand) is not bool:
        raise ToolError("Choose an ISO size and a boolean left_hand flag.")
    params = {}
    if length_mm is not None:
        positive(length_mm)
        params.update(length_mode="length", length=length_mm)
    if options:
        if (options.get("fit", "none") not in F.THREAD_FIT_CLEARANCE
                or type(options.get("lead_in", True)) is not bool
                or type(options.get("starts", 1)) is not int or not 1 <= options.get("starts", 1) <= 8):
            raise ToolError("Check thread fit, lead-in and number of starts.")
        params.update(options)
    ref = face_ref(doc, part_id, face_id)
    return insert(doc, "thread", faces=[ref], size=size, left_hand=left_hand, **params)


def positive(*values):
    if not all(number(v) and 0 < v <= 1e9 for v in values):
        raise ToolError("Expected positive lengths in mm.")


def curves(doc, sketch_id):
    result = doc.state.sketches.get(sketch_id) if isinstance(sketch_id, str) else None
    if not result:
        raise ToolError("Select an active sketch.")
    ids = [i for i, e in result.sketch.entities.items()
           if not e.get("construction") and e["type"] in ("line", "arc", "circle", "spline", "ellipse")]
    if not ids:
        raise ToolError("No usable sketch curves.")
    return ids


def path_sketch(doc, plane, points_mm):
    if (plane not in ("Top", "Front", "Right") or not isinstance(points_mm, list)
            or not 2 <= len(points_mm) <= 64
            or any(not isinstance(p, list) or len(p) != 2 or not all(number(v) and abs(v) <= 1e9 for v in p)
                   for p in points_mm) or len(set(map(tuple, points_mm))) != len(points_mm)):
        raise ToolError("Choose a standard plane and 2–64 distinct 2D points.")
    sk = Sketch()
    previous = None
    for point in points_mm:
        current = sk.add_point(*point)
        sk.add_constraint("fix", current, value=point)
        if previous is not None:
            sk.add_line(previous, current)
        previous = current
    if not sk.solve():
        raise ToolError("The path constraints do not solve.")
    return insert(doc, "sketch", plane=dict(kind="std", name=plane), sketch=sk.to_dict(),
                  expected_regions=0)


def frame(doc, sketch_id, family, size, corner="miter"):
    from freeshape import frames
    if (not isinstance(family, str) or family not in frames.FAMILIES or not isinstance(size, str)
            or size not in dict(frames.FAMILIES[family]["sizes"])):
        raise ToolError("Choose family and size from frame/catalog.")
    if corner not in ("miter", "butt", "coped", "none"):
        raise ToolError("Unknown corner treatment.")
    path = [["edge", dict(kind="sketch_curve", sketch=sketch_id, entity=i, type=-1)]
            for i in curves(doc, sketch_id)]
    return insert(doc, "frame", family=family, path=path, corner=corner, **{"size_"+family: size})


def trim(doc, keep_ids, trim_ids):
    for group in (keep_ids, trim_ids):
        if set(verification.strings(group, "member IDs")) - doc.state.frames.keys():
            raise ToolError("Select current frame members.")
    if set(keep_ids) & set(trim_ids):
        raise ToolError("The two groups must be disjoint.")
    return insert(doc, "frame_trim", group_1=[["part", i] for i in keep_ids],
                  group_2=[["part", i] for i in trim_ids])


def cap(doc, part_id, face_id, thickness_mm):
    positive(thickness_mm)
    return insert(doc, "end_cap", faces=[["face", face_ref(doc, part_id, face_id)]], thickness=thickness_mm)


def gusset(doc, part_id, edge_id, length_mm, thickness_mm):
    positive(length_mm, thickness_mm)
    ref, = geometry.edge_references(doc, part_id, [edge_id])
    return insert(doc, "gusset", edges=[["edge", ref]], length=length_mm, thickness=thickness_mm)


def pattern(doc, sketch_id, count, *, step_mm=None, center_mm=None, angle_degrees=360):
    entities = curves(doc, sketch_id)
    if type(count) is not int or not 2 <= count <= 64 or len(entities)*count > 256:
        raise ToolError("Choose 2–64 instances with at most 256 curves in total.")
    pair = step_mm if step_mm is not None else center_mm
    if not isinstance(pair, list) or len(pair) != 2 or not all(number(v) and abs(v) <= 1e9 for v in pair):
        raise ToolError("Provide two sketch coordinates in mm.")
    feature = deepcopy(doc.feature(sketch_id))
    sk = Sketch.from_dict(feature["params"]["sketch"])
    if step_mm is not None:
        length = hypot(*step_mm)
        positive(length)
        sketch_ops.linear_pattern(sk, entities, [v/length for v in step_mm], count, length)
    else:
        if not number(angle_degrees) or not 0 < abs(angle_degrees) <= 360:
            raise ToolError("Choose a nonzero sweep of at most 360 degrees.")
        sketch_ops.circular_pattern(sk, entities, center_mm, count, angle_degrees)
    return save_pattern(doc, sketch_id, feature, sk)


def resize_pattern(doc, sketch_id, pattern_id, count):
    curves(doc, sketch_id)
    feature = deepcopy(doc.feature(sketch_id))
    sk = Sketch.from_dict(feature["params"]["sketch"])
    pat = sketch_ops.pattern_lines(sk).get(pattern_id) if isinstance(pattern_id, str) else None
    if not pat or type(count) is not int or not 2 <= count <= 64 or len(pat["source"])*count*pat.get("count2", 1) > 256:
        raise ToolError("Use a current pattern ID, 2–64 instances and at most 256 curves.")
    sketch_ops.set_pattern_counts(sk, pattern_id, count=count)
    return save_pattern(doc, sketch_id, feature, sk)


def save_pattern(doc, sketch_id, feature, sk):
    from .tools import _replace_checked
    if not sk.solve():
        raise ToolError("The pattern constraints do not solve.")
    feature["params"]["sketch"] = sk.to_dict()
    _replace_checked(doc, doc.feature_index(sketch_id), feature)
    return topology.sketch(doc, sketch_id)


def register(query):
    text = {"type": "string"}
    length = {"type": "number", "exclusiveMinimum": 0}
    ids = dict(type="array", minItems=1, uniqueItems=True, items=text)
    pair = dict(type="array", minItems=2, maxItems=2, items={"type": "number"})
    face = dict(part_id=text, face_id=text)
    if hasattr(K, "import_stl"):
        query("exchange/import_stl", "Import a workspace STL in mm. Open meshes may produce surfaces.",
              import_stl, dict(filename=text))
    if hasattr(F, "nut_dims") and "scope" in F.default_params("hole"):
        query("feature/fastener_holes", "Drill ISO clearance holes in one part at sketch points or circle "
              "centres. Optional head recesses and opposite nut pockets. Clearance is per side.",
              fastener, dict(sketch_id=text, part_id=text, size={"enum": sorted(F.CLEARANCE.keys() & F.TAP_DRILL.keys())}),
              dict(style={"enum": ["simple", "counterbore", "countersink"]},
                   fit={"enum": ["close", "normal", "loose"]}, nut={"enum": ["none", "hex", "square"]},
                   nut_clearance_mm=dict(type="number", minimum=0, maximum=5)))
    if "thread" in F.RUNNERS:
        options = dict(left_hand={"type": "boolean"}, length_mm=length)
        if hasattr(F, "THREAD_FIT_CLEARANCE"):
            options.update(fit={"enum": list(F.THREAD_FIT_CLEARANCE)}, lead_in={"type": "boolean"},
                           starts=dict(type="integer", minimum=1, maximum=8))
        query("feature/thread", "Model an ISO thread on a cylindrical face from geometry/topology. "
              "Use a shaft at major diameter or a tap drill bore.", thread,
              dict(face, size={"enum": list(K.ISO_PITCH)}), options)
    if hasattr(sketch_ops, "set_pattern_counts"):
        seed = dict(sketch_id=text, count=dict(type="integer", minimum=2, maximum=64))
        query("sketch/resize_pattern", "Change a live pattern count. Get pattern_id from sketch/inspect.",
              resize_pattern, dict(seed, pattern_id=text))
        query("sketch/linear_pattern", "Repeat all sketch curves by a 2D step. Count includes the seed.",
              pattern, dict(seed, step_mm=pair))
        query("sketch/circular_pattern", "Repeat all sketch curves about a sketch point. Count includes the seed.",
              pattern, dict(seed, center_mm=pair), dict(angle_degrees={"type": "number"}))
    if "frame" in F.RUNNERS:
        from freeshape import frames
        query("sketch/path", "Create an open path of straight segments for frame/create.", path_sketch,
              dict(plane={"enum": ["Top", "Front", "Right"]},
                   points_mm=dict(type="array", minItems=2, maxItems=64, items=pair)))
        query("frame/catalog", "List section families and sizes for frame/create.",
              lambda doc: {k: [label for label, _ in v["sizes"]] for k, v in frames.FAMILIES.items()}, {})
        query("frame/create", "Build members along all nonconstruction curves in an active sketch.",
              frame, dict(sketch_id=text, family=text, size=text), dict(corner={"enum": ["miter","butt","coped","none"]}))
        query("frame/cut_list", "Group current members by profile, length in mm and end angles in degrees.",
              lambda doc: frames.cut_list(doc.state, {}), {})
        query("frame/trim", "Trim the second group of members against the first.", trim,
              dict(keep_ids=ids, trim_ids=ids))
        query("frame/end_cap", "Cap a planar end face from geometry/topology.", cap, dict(face, thickness_mm=length))
        query("frame/gusset", "Add a triangular gusset at an inside corner edge.", gusset,
              dict(part_id=text, edge_id=text, length_mm=length, thickness_mm=length))
