"""Measurements and revision tokens for the current Part Studio."""
import hashlib
import json
import weakref
from uuid import uuid4

from freeshape import kernel as K
from lib_gab import ToolError
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRep import BRep_Tool
from OCP.Bnd import Bnd_Box
from OCP.TopAbs import TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer

METRICS = ("area_mm2", "center_mm", "face_count", "edge_count", "closed", "valid")


def revision(doc):
    # A native rebuild replaces state even when undo restores identical inputs.
    marker = getattr(doc, "_bridge_state", None)
    if marker is None or marker[0]() is not doc.state:
        marker = doc._bridge_state = (weakref.ref(doc.state), uuid4().hex)
    fields = [marker[1], doc.uid, doc.features, doc.configs, doc.rollback, doc.part_overrides, doc.errors, doc.named_views]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _closed(shape):
    shells = TopExp_Explorer(shape, TopAbs_SHELL)
    if not shells.More():
        raise ValueError("No shell to check")
    while shells.More():
        if not BRep_Tool.IsClosed_s(shells.Current()):
            return False
        shells.Next()
    return True


def part_metrics(part, metrics):
    shape = part.shape
    solids = K.solids(shape)
    if not solids:
        raise ValueError("Volume requires a solid")
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    if box.IsVoid() or any((box.IsOpenXmin(), box.IsOpenYmin(), box.IsOpenZmin(), box.IsOpenXmax(), box.IsOpenYmax(), box.IsOpenZmax())):
        raise ValueError("No finite bounds")
    bounds = (*box.CornerMin().Coord(), *box.CornerMax().Coord())
    result = dict(part_id=part.id, solid_count=len(solids), volume_mm3=K.volume(shape),
                  min_mm=list(bounds[:3]), max_mm=list(bounds[3:]),
                  extent_mm=[b-a for a, b in zip(bounds, bounds[3:])])
    if result["volume_mm3"] <= 0:
        raise ValueError("Nonpositive solid volume")
    if "area_mm2" in metrics or "center_mm" in metrics:
        props = K.mass_props(shape)
        if "area_mm2" in metrics:
            if props["area"] <= 0:
                raise ValueError("Nonpositive solid area")
            result["area_mm2"] = props["area"]
        if "center_mm" in metrics:
            result["center_mm"] = props["centroid"].tolist()
    if "face_count" in metrics:
        result["face_count"] = len(K.faces(shape))
    if "edge_count" in metrics:
        result["edge_count"] = len(K.edges(shape))
    if "closed" in metrics:
        result["closed"] = _closed(shape)
    if "valid" in metrics:
        result["valid"] = BRepCheck_Analyzer(shape).IsValid()
    return result


def strings(values, name):
    if (not isinstance(values, list) or not values or
            not all(isinstance(v, str) and v for v in values) or len(set(values)) != len(values)):
        raise ToolError(f"Provide distinct nonempty {name}.")
    return values


def measure(doc, part_ids=None, metrics=None):
    from .outcomes import timing
    with timing("measurement_ms"):
        return _measure(doc, part_ids, metrics)


def _measure(doc, part_ids, metrics):
    parts = doc.state.parts
    ids = list(parts) if part_ids is None else strings(part_ids, "part IDs")
    if set(ids) - parts.keys():
        raise ToolError("Unknown part ID. Inspect the active studio again.")
    if metrics is not None and set(strings(metrics, "metrics")) - set(METRICS):
        raise ToolError("Unknown metric.")
    rows = []
    pid = doc.uid
    try:
        for pid in ids:
            rows.append(part_metrics(parts[pid], metrics or ()))
        result = dict(document_id=doc.uid, revision=revision(doc), frame="studio", units="mm",
                      scope="selection" if part_ids is not None else "studio",
                      part_count=len(rows), solid_count=sum(row["solid_count"] for row in rows),
                      volume_mm3=sum(row["volume_mm3"] for row in rows), parts=rows,
                      errors=dict(doc.errors), warnings=[])
        json.dumps(result, allow_nan=False)
        return result
    except Exception as exc:
        raise ToolError(f"MEASUREMENT_FAILED for {pid}: {exc}") from exc
