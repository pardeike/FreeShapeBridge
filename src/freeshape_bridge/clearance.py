"""Read-only assembly clearance checks in world millimetres."""
from itertools import chain, combinations, islice, product
from math import hypot, radians

import numpy as np
from freeshape import kernel as K
from freeshape.assembly import rot_about
from lib_gab import ToolError
from OCP.BRepExtrema import BRepExtrema_DistShapeShape

from . import assemblies
from .assertions import number
from .verification import strings


def _pair(first, second, clearance, tolerance):
    a, (low_a, high_a) = first
    b, (low_b, high_b) = second
    lower_bound = hypot(*np.maximum(0, np.maximum(low_a-high_b, low_b-high_a)))
    volume = 0.
    if lower_bound <= tolerance:
        common = K.common(a, b, check=True)
        if K.solids(common):
            volume = K.volume(common)
            if not number(volume) or volume <= 0:
                raise ValueError("Invalid intersection volume.")
    # Distant pairs need neither a Boolean nor a distance solve. Keep exact
    # gaps for nearby clear pairs, including the tolerance boundary.
    if lower_bound > clearance + max(1., tolerance):
        return dict(classification="clear", gap_mm=None, gap_lower_bound_mm=lower_bound,
                    common_mm3=0., witnesses_mm=None)
    distance = BRepExtrema_DistShapeShape(a, b)
    if not distance.IsDone() or not distance.NbSolution():
        raise ValueError("No distance solution.")
    gap = distance.Value()
    if not number(gap) or gap < 0:
        raise ValueError("Invalid distance.")
    if 0 < volume <= tolerance**3:
        raise ValueError("Intersection below the volume resolution.")
    if volume > 0:
        kind = "overlap"
    elif gap <= tolerance:
        kind = "contact"
    elif gap + tolerance < clearance:
        kind = "insufficient_gap"
    else:
        kind = "clear"
    return dict(classification=kind, gap_mm=gap, common_mm3=volume,
                witnesses_mm=[list(distance.PointOnShape1(1).Coord()), list(distance.PointOnShape2(1).Coord())])


def check(doc, instance_ids, revision, clearance_mm, *, tolerance_mm=.0001, against_rest=False,
          exclude=(), limit=64, mate_id=None, angles_degrees=None):
    assemblies.require_revision(doc, revision)
    selected = set(strings(instance_ids, "instance IDs"))
    ids = [row["id"] for row in doc.instances]
    if selected - set(ids) or (len(selected) < 2 and not against_rest):
        raise ToolError("Select known instances to compare.")
    if (not number(clearance_mm) or not number(tolerance_mm) or clearance_mm < 0 or not 0 <= tolerance_mm <= 1e9
            or type(against_rest) is not bool or type(limit) is not int or not 1 <= limit <= 64):
        raise ToolError("Provide nonnegative distances and a pair limit from 1 to 64.")
    excluded = set()
    if not isinstance(exclude, (list, tuple)) or len(exclude) > 256:
        raise ToolError("Provide up to 256 pair exclusions.")
    for pair in exclude:
        if len(strings(pair, "excluded IDs")) != 2 or set(pair) - set(ids):
            raise ToolError("Exclude pairs of known instances.")
        excluded.add(frozenset(pair))
    comparisons = combinations(instance_ids, 2)
    if against_rest:
        rest = [iid for iid in ids if iid not in selected]
        comparisons = chain(comparisons, product(instance_ids, rest))
    candidates = ((a, b) for a, b in comparisons if frozenset((a, b)) not in excluded)
    pairs = list(islice(candidates, limit+1))
    response = dict(revision=revision, document_id=doc.uid, clearance_mm=clearance_mm,
                    tolerance_mm=tolerance_mm, frame="assembly", truncated=len(pairs) > limit)

    def evaluate(poses):
        cache = {}
        def shape(iid):
            if iid in doc.errors or iid not in doc.parts:
                raise ValueError(f"Unresolved instance {iid}.")
            if iid not in cache:
                placed = (K.located(doc.parts[iid].shape, np.asarray(poses[iid]))
                          if iid in poses else doc.world_shape(iid))
                if not K.solids(placed) or not K.is_valid(placed):
                    raise ValueError(f"Invalid solid {iid}.")
                cache[iid] = placed, K.bbox(placed)
            return cache[iid]

        rows = []
        for a,b in pairs[:limit]:
            try:
                result = _pair(shape(a), shape(b), clearance_mm, tolerance_mm)
            except Exception as exc:
                result = dict(classification="indeterminate", reason=str(exc), gap_mm=None, common_mm3=None)
            rows.append(dict(instance_ids=[a,b], **result))
        return dict(pairs=rows, truncated=len(pairs) > limit)

    if mate_id is None and angles_degrees is None:
        return response | evaluate({})
    if (not isinstance(mate_id, str) or not isinstance(angles_degrees, list)
            or not 1 <= len(angles_degrees) <= 12 or len(angles_degrees)*min(limit,len(pairs)) > 128
            or not all(number(a) and abs(a) <= 360 for a in angles_degrees)):
        raise ToolError("Provide a revolute mate and up to 12 relative angles, at most 128 pair checks.")
    mate, endpoints = assemblies._mate_for_motion(doc, mate_id, "revolute", revision)
    samples = []
    for angle in angles_degrees:
        poses = assemblies.isolated_placements(doc, mate, endpoints,
                    lambda axis, sign: rot_about(axis["z"], radians(angle*sign), axis["o"]))
        samples.append(dict(angle_degrees=angle, **evaluate(poses)))
    return dict(response, samples=samples, continuous=False)
