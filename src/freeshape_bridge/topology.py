"""Bounded studio topology and independent geometric passage checks."""
from freeshape.sketch import Sketch
import hashlib
import json
from itertools import product
from math import dist, hypot, isfinite, isclose, tau

import numpy as np

from freeshape import kernel as K
from freeshape.expr import var_names
from lib_gab import ToolError
from OCP.TopAbs import TopAbs_REVERSED

from . import geometry, verification
from .assertions import number


def vector(value):
    return isinstance(value, list) and len(value) == 3 and all(number(x) and abs(x) <= 1e9 for x in value)


def _through_wall(shape, start, end, radius):
    """Conservative proof for a complete straight bore. Split walls may be inconclusive."""
    direction = np.subtract(end, start)
    length = np.linalg.norm(direction)
    axis = direction / length
    projections = [(corner - np.asarray(start)) @ axis for corner in product(*zip(*K.bbox(shape)))]
    if min(projections) < -1e-6 or max(projections) > length + 1e-6:
        return False
    for face in K.faces(shape):
        info = K.face_info(face)
        if "axis" not in info:
            continue
        point, normal, r, low, high, inward = K.cylinder_face_frame(face)
        if (inward and r >= radius and abs(normal @ axis) >= 1 - 1e-10
                and np.linalg.norm(np.cross(point - start, axis)) <= 1e-6
                and isclose(info["area"], tau * r * (high - low), rel_tol=1e-7)):
            return True
    return False


def passage(doc, part_id, start_mm, end_mm, radius_mm):
    if (not vector(start_mm) or not vector(end_mm) or dist(start_mm, end_mm) < 1e-6
            or not number(radius_mm) or not 1e-6 < radius_mm <= 1e9):
        raise ToolError("Provide two distinct studio points and a positive radius in mm.")
    part = geometry._part(doc, part_id)
    if not K.solids(part.shape) or not K.is_valid(part.shape):
        raise ToolError("Passage requires valid solid geometry.")
    direction = [b-a for a,b in zip(start_mm, end_mm)]
    try:
        probe = K.cylinder(start_mm, direction, radius_mm, hypot(*direction))
        common = K.common(part.shape, probe, check=True)
        blocked = bool(K.solids(common))
        through = not blocked and _through_wall(part.shape, start_mm, end_mm, radius_mm)
        volume = K.volume(common) if blocked else 0
        if not isfinite(volume) or (blocked and volume <= 0):
            raise ValueError("Invalid intersection volume")
    except Exception as exc:
        raise ToolError(f"MEASUREMENT_FAILED: {exc}") from exc
    return dict(part_id=part_id, revision=verification.revision(doc), clear=not blocked, through_verified=through,
                obstruction_mm3=volume, frame="studio")


def face_rows(shape, token):
    faces = K.faces(shape)
    adjacent = {}
    boundaries = []
    for index, face in enumerate(faces):
        edges = [edge for edge in K.edges(face) if K.edge_info(edge)["len"] > 1e-8]
        boundaries.append(edges)
        for edge in edges:
            adjacent.setdefault(hash(edge), []).append((edge, index))
    for index, face in enumerate(faces):
        info = K.face_info(face)
        surface = K.BRepAdaptor_Surface(face).GetType().name.removeprefix("GeomAbs_").lower()
        neighbors = {j for edge in boundaries[index] for other,j in adjacent[hash(edge)]
                     if j != index and edge.IsSame(other)}
        row = dict(face_id=f"{token}/{index}", surface=surface, area_mm2=info["area"],
                   centroid_mm=info["c"], reversed=face.Orientation() == TopAbs_REVERSED,
                   adjacent_faces=[f"{token}/{j}" for j in sorted(neighbors)])
        if "n" in info:
            row["normal"] = info["n"]
        elif "axis" in info:
            row.update(axis=info["axis"], radius_mm=info["r"], axis_point_mm=info["axis_p"])
        yield row


def query(doc, part_id, kind, **filters):
    part = geometry._part(doc, part_id)
    limit = filters.pop("limit", 50)
    cursor = filters.pop("cursor", None)
    if type(limit) is not int or not 1 <= limit <= 100 or kind not in ("edges", "faces"):
        raise ToolError("Choose faces or edges and a limit of 1 to 100.")
    allowed = {"radius_mm", "tolerance_mm", "parallel"}
    allowed.add("length_mm" if kind == "edges" else "surface")
    if filters.keys() - allowed:
        raise ToolError("Unknown topology filter.")
    for key in ("radius_mm", "tolerance_mm", "length_mm"):
        if key in filters and (not number(filters[key]) or filters[key] < 0):
            raise ToolError(f"Invalid {key}.")
    axis = filters.get("parallel")
    if "parallel" in filters and (not vector(axis) or not hypot(*axis)):
        raise ToolError("Provide a nonzero direction.")
    if "surface" in filters and not isinstance(filters["surface"], str):
        raise ToolError("Provide a surface type.")
    rev = verification.revision(doc)
    token = hashlib.sha256(json.dumps([rev, part_id, kind, filters], sort_keys=True).encode()).hexdigest()[:20]
    offset = 0
    if cursor is not None:
        prefix, _, position = str(cursor).partition("/")
        if prefix != token or not position.isdecimal() or len(position) > 10:
            raise ToolError("STALE_CURSOR: repeat the topology query without a cursor.")
        offset = int(position)
    rows = face_rows(part.shape, rev + "/" + part_id) if kind == "faces" else geometry.list_edges(doc, part_id, selection_id=token)["edges"]
    hits = []
    for row in rows:
        if "surface" in filters and row["surface"] != filters["surface"]:
            continue
        if any(key in filters and (key not in row or abs(row[key]-filters[key]) > filters.get("tolerance_mm", .001))
               for key in ("radius_mm", "length_mm")):
            continue
        if axis:
            direction = row.get("normal", row.get("axis"))
            if not direction and "endpoints_mm" in row:
                a, b = row["endpoints_mm"]
                direction = [y-x for x,y in zip(a,b)]
            if not direction or not hypot(*direction):
                continue
            cosine = sum(x*y for x,y in zip(axis, direction)) / (hypot(*axis)*hypot(*direction))
            if abs(cosine) < 1-1e-9:
                continue
        hits.append(row)
    end = offset + limit
    return dict(revision=rev, frame="studio", part_id=part_id, items=hits[offset:end],
                total=len(hits), truncated=end < len(hits), cursor=f"{token}/{end}" if end < len(hits) else None)


def sketch(doc, sketch_id):
    feature = doc.feature(sketch_id)
    if not feature or feature["type"] != "sketch":
        raise ToolError("Select a sketch feature.")
    result = doc.state.sketches.get(sketch_id)
    data = dict(sketch_id=sketch_id, revision=verification.revision(doc), error=doc.errors.get(sketch_id),
                dependents=[f["id"] for f in doc.features if sketch_id in doc._sketches_used(f)])
    if not result:
        return dict(data, reason="Check rollback, suppression, the sketch plane and driving expressions.")
    model = Sketch.from_dict(result.sketch.to_dict())
    model.solve()
    data["patterns"] = [dict(pattern_id=i, kind=e["pattern"].get("kind", "linear"),
                             count=e["pattern"]["count"]) for i, e in model.entities.items()
                        if isinstance(e.get("pattern"), dict)]
    expressions = {c["id"]: c["expr"] for c in model.constraints if c.get("expr")}
    names = {name for expr in expressions.values() for name in var_names(expr)}
    variables = [f["id"] for f in doc.features if f["type"] == "variable"
                 and f["params"]["name"].lstrip("#") in names]
    data.update(degrees_of_freedom=model.status["dof"], failed_constraints=sorted(model.status["bad"]),
                driving_expressions=expressions, variables=variables, region_count=len(result.regions),
                areas_mm2=[K.face_info(face)["area"] for face in result.regions])
    if not result.regions:
        data["reason"] = "No closed profile. Check gaps, overlapping edges and construction geometry."
    return data


def section(doc, part_ids, plane, offset_mm):
    """Report actual section curves, independent of the driving sketch."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    ids = verification.strings(part_ids, "part IDs")
    if len(ids) > 2 or plane not in ("Top", "Front", "Right") or not number(offset_mm) or abs(offset_mm) > 1e9:
        raise ToolError("Choose one or two parts, a standard plane and a numeric offset in mm.")
    cut = K.std_plane(plane).offset(offset_mm)
    shapes = []
    parts = []
    for pid in ids:
        edges = K.plane_section(geometry._part(doc, pid).shape, cut)
        if not edges:
            raise ToolError(f"No section curves found for {pid}. Check the plane and offset.")
        if len(edges) > 128:
            raise ToolError("Section exceeds 128 edges per part. Choose another offset.")
        curves = []
        for edge in edges:
            info = K.edge_info(edge)
            row = dict(length_mm=info["len"], kind="curve")
            if "p0" in info:
                row.update(kind="line", start_mm=info["p0"], end_mm=info["p1"])
            elif "r" in info:
                row.update(kind="circular", center_mm=info["center"], radius_mm=info["r"])
            curves.append(row)
        parts.append(dict(part_id=pid, curves=curves))
        shapes.append(K.compound(edges))
    result = dict(frame="studio", revision=verification.revision(doc), plane=plane,
                  offset_mm=offset_mm, parts=parts)
    if len(shapes) == 2:
        distance = BRepExtrema_DistShapeShape(*shapes)
        if not distance.IsDone() or not distance.NbSolution() or not number(distance.Value()):
            raise ToolError("MEASUREMENT_FAILED: Could not measure the section outlines.")
        result["outline_gap_mm"] = distance.Value()
    return result
