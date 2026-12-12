"""Build editable profiles on parallel planes using FreeShape's own features."""
from freeshape import features as F, kernel as K
from freeshape.expr import parse_number
from freeshape.sketch import Sketch
from lib_gab import ToolError

from . import assertions


def schema():
    from .checked import object_schema
    length = {"anyOf": [{"type": "number"}, {"type": "string", "minLength": 1}]}
    point = dict(x_mm={"type": "number"}, y_mm={"type": "number"}, offset_mm=length)
    circle = dict(point, diameter_mm=length)
    box = dict(point, width_mm=length, height_mm=length, radius_mm=dict(type="number", minimum=0))
    section = {"oneOf": [object_schema(circle, circle), object_schema(box, box)]}
    options = {}
    if "start_cond" in F.default_params("loft"):
        options = dict(normal_start={"type": "boolean"}, normal_end={"type": "boolean"})
    return object_schema(dict(plane={"enum": ["Top", "Front", "Right"]},
                              operation={"enum": ["new", "add", "remove"]},
                              part_id={"type": "string", "minLength": 1},
                              sections=dict(type="array", minItems=1, maxItems=6, items=section),
                              depth_mm=length, reverse={"type": "boolean"}, **options),
                         ["plane", "operation", "sections"])


def validate(spec):
    if not isinstance(spec, dict) or spec.get("plane") not in ("Top", "Front", "Right"):
        raise ToolError("Choose Top, Front or Right.")
    op = spec.get("operation")
    if op not in ("new", "add", "remove") or spec.keys() - schema()["properties"].keys():
        raise ToolError("Choose new, add or remove and check the profile fields.")
    if op == "new":
        if "part_id" in spec:
            raise ToolError("Omit part_id for a new solid.")
    elif not isinstance(spec.get("part_id"), str) or not spec["part_id"]:
        raise ToolError("Select the target part for add or remove.")
    rows = spec.get("sections")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 6:
        raise ToolError("Provide 1 to 6 sections.")
    for key in ("normal_start", "normal_end"):
        if key in spec and (len(rows) == 1 or type(spec[key]) is not bool):
            raise ToolError("Normal end conditions require a loft and boolean flags.")
    if len(rows) == 1:
        if "depth_mm" not in spec or type(spec.get("reverse", False)) is not bool:
            raise ToolError("One section needs depth_mm and accepts an optional reverse flag.")
        _check_value("depth_mm", spec["depth_mm"])
    elif "depth_mm" in spec or "reverse" in spec:
        raise ToolError("Loft sections supply their own offsets. Omit depth_mm and reverse.")
    for row in rows:
        required = {"x_mm", "y_mm", "offset_mm"}
        if not isinstance(row, dict) or set(row) not in (
                required | {"width_mm", "height_mm", "radius_mm"}, required | {"diameter_mm"}):
            raise ToolError("Each section needs x_mm, y_mm, offset_mm and box dimensions or diameter_mm.")
        for key, value in row.items():
            _check_value(key, value)


def _check_value(key, value):
    if isinstance(value, str) and key not in ("x_mm", "y_mm", "radius_mm") and value.strip():
        return
    if not assertions.number(value) or abs(value) > 1e9:
        raise ToolError(f"Invalid {key}.")
    if key not in ("x_mm", "y_mm", "offset_mm") and (value < 0 or value == 0 and key != "radius_mm"):
        raise ToolError(f"Invalid {key}.")


def _length(doc, value, key):
    result = parse_number(value, variables=doc.state.vars)
    _check_value(key, result)
    return result


def _dimension(sketch, kind, refs, value, expression):
    c = sketch.add_constraint(kind, *refs, value=value)
    if isinstance(expression, str):
        c["expr"] = expression


def _rectangle(sk, row, width, height):
    x, y, r = row["x_mm"], row["y_mm"], row["radius_mm"]
    if 2*r >= min(width, height):
        raise ToolError("Corner radius must be less than half the shorter side.")
    # Constrain the four corner centres as a rectangle. Moving one dimension
    # then carries its tangent endpoints and preserves the arc radii.
    corners = [sk.add_point(u, v) for u, v in (
        (x+r, y+r), (x+width-r, y+r), (x+width-r, y+height-r), (x+r, y+height-r))]
    sk.add_constraint("fix", corners[0], value=[x+r, y+r])
    for i, a in enumerate(corners):
        b = corners[(i+1) % 4]
        sk.add_constraint("vertical" if i % 2 else "horizontal", a, b)
        if i < 2:
            raw = row[("width_mm", "height_mm")[i]]
            expr = f"({raw}) - {2*r}" if isinstance(raw, str) and r else raw
            _dimension(sk, "distance", [a, b], (height if i else width)-2*r, expr)
        if not r:
            sk.add_line(a, b)
    if not r:
        return
    directions = [(-1, 0), (0, -1), (1, 0), (0, 1)]
    arcs = []
    for i, center in enumerate(corners):
        cx, cy = sk.points[center]
        ends = []
        for j in (i, (i+1) % 4):
            dx, dy = directions[j]
            end = sk.add_point(cx+r*dx, cy+r*dy)
            sk.add_constraint("horizontal" if dx else "vertical", center, end)
            ends.append(end)
        arc = sk.add_arc(center, *ends)
        sk.add_constraint("radius", arc, value=r)
        arcs.append(ends)
    for i, (start, _) in enumerate(arcs):
        sk.add_line(arcs[i-1][1], start)


def _sketch(doc, row):
    sketch = Sketch()
    if "diameter_mm" in row:
        diameter = _length(doc, row["diameter_mm"], "diameter_mm")
        point = [row["x_mm"], row["y_mm"]]
        center = sketch.add_point(*point)
        sketch.add_constraint("fix", center, value=point)
        circle = sketch.add_circle(center, diameter / 2)
        _dimension(sketch, "diameter", [circle], diameter, row["diameter_mm"])
    else:
        _rectangle(sketch, row, _length(doc, row["width_mm"], "width_mm"),
                   _length(doc, row["height_mm"], "height_mm"))
    if not sketch.solve() or sketch.status["dof"]:
        raise ToolError("The profile could not be fully constrained.")
    return sketch.to_dict()


def build(doc, profile):
    """Only called on the checked edit's scratch document."""
    from . import tools
    if doc.rollback is not None:
        raise ToolError("Move the rollback bar to the end of the studio first.")
    op, target = profile["operation"], profile.get("part_id")
    validate_state = tools._part_volume_change(doc, target, op) if target else None
    existing = set(doc.state.parts)
    rows = profile["sections"]
    offsets = [_length(doc, row["offset_mm"], "offset_mm") for row in rows]
    if len(rows) > 1 and not (all(a < b for a, b in zip(offsets, offsets[1:]))
                             or all(a > b for a, b in zip(offsets, offsets[1:]))):
        raise ToolError("Order loft sections by strictly increasing or decreasing offset.")
    start = len(doc.features)
    refs = []
    for row in rows:
        plane = {"kind": "std", "name": profile["plane"]}
        if row["offset_mm"] != 0:
            fid = tools._add_feature(doc, "plane", type="offset", refs=[{"k": "plane", "ref": plane}],
                                     offset=row["offset_mm"])
            plane = dict(kind="plane", fid=fid)
        sid = tools._add_feature(doc, "sketch", plane=plane, sketch=_sketch(doc, row))
        refs.append(F.region_ref(doc.state, sid, doc.state.sketches[sid].regions[0]))
    params = dict(op=op, scope=[target] if target else [], validate_state=validate_state)
    if len(rows) == 1:
        depth = _length(doc, profile["depth_mm"], "depth_mm")
        # FreeShape retries a missed blind cut backwards. An agent supplied
        # an explicit direction, so reject a miss before that fallback.
        if op == "remove":
            sketch = doc.state.sketches[sid]
            normal = sketch.plane.normal
            cutter = K.extrude(sketch.regions, -normal if profile.get("reverse") else normal, depth)
            if not K.intersects(doc.state.parts[target].shape, cutter):
                raise ToolError("Cut misses the target. Check the offset, depth and reverse flag.")
        fid = tools._add_feature(doc, "extrude", regions=refs, depth=profile["depth_mm"],
                                 flip=profile.get("reverse", False), **params)
    else:
        profiles = [dict(kind="region", ref=ref) for ref in refs]
        for end in ("start", "end"):
            if profile.get("normal_" + end):
                params[end + "_cond"] = "normal"
        fid = tools._add_feature(doc, "loft", profiles=profiles, **params)
    if not target:
        created = set(doc.state.parts) - existing
        if len(created) != 1 or not existing <= doc.state.parts.keys():
            raise ToolError("Expected one new part.")
        target, = created
    part = doc.state.parts[target]
    if len(K.solids(part.shape)) != 1 or not K.is_valid(part.shape):
        raise ToolError("The operation must leave one valid solid in the target part.")
    return dict(feature_id=fid, part_id=target, feature_ids=[f["id"] for f in doc.features[start:]])
