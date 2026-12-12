"""Describe current solid edges and turn selections into native feature references."""

import json
from uuid import uuid4

from freeshape import features as F, kernel as K
from lib_gab import ToolError

from .verification import revision


def _part(doc, part_id):
    part = doc.state.parts.get(part_id) if isinstance(part_id, str) else None
    if part is None:
        raise ToolError("Select a current part ID.")
    if part_id in doc.state.sheet:
        raise ToolError("Use the sheet metal edge tools for sheet metal parts.")
    return part


def list_edges(doc, part_id, *, selection_id=None, candidates_only=False):
    part = _part(doc, part_id)
    if F.is_compound_part(part) or len(K.solids(part.shape)) != 1:
        raise ToolError("Select a part with a single solid.")
    selection_id = selection_id or uuid4().hex
    seams = K.seam_edge_indices(part.shape)
    selected = {}
    result = []
    for index, edge in enumerate(K.edges(part.shape)):
        if index in seams:
            continue
        info = K.edge_info(edge)
        if info["len"] <= 1e-8:
            continue
        edge_id = f"{selection_id}/{index}"
        selected[edge_id] = edge
        item = {"edge_id": edge_id, "length_mm": info["len"], "centre_mm": info["c"]}
        try:
            item["convex"] = K.edge_context(part.shape, edge)["convex"]
        except (K.KernelError, RuntimeError):
            item["convex"] = None
        if "p0" in info:
            item["endpoints_mm"] = [info["p0"], info["p1"]]
        if "r" in info:
            item["axis"] = info["axis"]
            item["radius_mm"] = info["r"]
            item["circle_centre_mm"] = info["center"]
        result.append(item)
        if candidates_only and len(result) > 8:
            break
    if candidates_only:
        return {"candidates": [{k: v for k, v in row.items() if k != "edge_id"} for row in result[:8]],
                "truncated": len(result) > 8, "revision": revision(doc)}
    doc._bridge_edge_selection = (part.id, part.shape, revision(doc), selected)
    return {"part_id": part.id, "edges": result}


def edge_references(doc, part_id, edge_ids):
    part = _part(doc, part_id)
    if (not isinstance(edge_ids, list) or not edge_ids
            or not all(isinstance(edge_id, str) for edge_id in edge_ids)
            or len(set(edge_ids)) != len(edge_ids)):
        raise ToolError("Provide one or more distinct edge IDs from the current selection.")
    selection = getattr(doc, "_bridge_edge_selection", None)
    if (selection is None or selection[0] != part.id or selection[1] is not part.shape
            or selection[2] != revision(doc) or set(edge_ids) - selection[3].keys()):
        candidates = list_edges(doc, part_id, candidates_only=True)
        raise ToolError("The edge selection changed. List the part's edges again. | " +
                        json.dumps(candidates, allow_nan=False, separators=(",", ":")))
    refs = []
    for edge_id in edge_ids:
        edge = selection[3][edge_id]
        ref = F.make_ref(part.id, edge, "edge", part.shape)
        try:
            resolved_part, resolved_edge = F.resolve(doc.state, ref, "edge")
        except K.KernelError as error:
            raise ToolError(str(error)) from None
        if resolved_part != part.id or not resolved_edge.IsSame(edge):
            raise ToolError("FreeShape could not identify the selected edge unambiguously.")
        refs.append(ref)
    return refs
