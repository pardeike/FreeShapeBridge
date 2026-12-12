"""Rejected selections must leave the live Part Studio intact."""
import pytest
from freeshape import features as F
from freeshape.document import Document
from lib_gab import ToolError

from freeshape_bridge import analysis, manufacturing as M, preview, tools, topology, verification


@pytest.fixture
def beam():
    doc = Document()
    seed = tools._rectangle(doc, "Top", 40, 10)
    tools._extrusion(doc, seed["feature_id"], 10)
    pid, = doc.state.parts
    sides = topology.query(doc, pid, "faces", parallel=[1, 0, 0])["items"]
    return doc, pid, [f["face_id"] for f in sides]


def test_face_ids_expire_after_view_change(beam):
    doc, pid, sides = beam
    assert len(M.faces(doc, pid, sides)) == 2
    before = verification.revision(doc)
    with pytest.raises(ToolError):
        preview.save_view(doc, "Bad", [0, 0, 0])
    assert verification.revision(doc) == before
    preview.save_view(doc, "Side", [1, 0, 0])
    with pytest.raises(ToolError, match="Refresh"):
        M.faces(doc, pid, sides)
    with pytest.raises(ToolError, match="new"):
        preview.save_view(doc, "Side", [0, 1, 0])


@pytest.mark.skipif("frame" not in F.RUNNERS, reason="requires frames")
def test_frame_preflight(beam):
    doc, pid, _ = beam
    before = verification.revision(doc)
    with pytest.raises(ToolError, match="distinct"):
        M.path_sketch(doc, "Top", [[0, 0], [1, 1], [0, 0]])
    with pytest.raises(ToolError, match="catalog"):
        M.frame(doc, doc.features[0]["id"], "shs", "unknown", "butt")
    with pytest.raises(ToolError, match="members"):
        M.trim(doc, [pid], [pid])
    assert verification.revision(doc) == before


def test_solver_rejects_overlapping_or_stale_faces(beam, tmp_path):
    pytest.importorskip("freeshape.simulation")
    doc, pid, sides = beam
    args = (doc, tmp_path, "stress", pid, "Steel S235", sides[:1])
    with pytest.raises(ToolError, match="distinct"):
        analysis.snapshot(*args, sides[:1], force_n=[1, 0, 0])
    with pytest.raises(ToolError, match="nonzero"):
        analysis.snapshot(*args, sides[1:], force_n=[0, 0, 0])
    with pytest.raises(ToolError, match="1/50"):
        analysis.snapshot(*args, sides[1:], force_n=[1, 0, 0], mesh_size_mm=.01)
    doc.undo()
    doc.redo()
    with pytest.raises(ToolError, match="Refresh"):
        analysis.snapshot(*args, sides[1:], force_n=[1, 0, 0])
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif("start_cond" not in F.default_params("loft"), reason="requires loft conditions")
def test_loft_conditions():
    from freeshape_bridge import profiles
    doc = Document()
    spec = dict(plane="Top", operation="new", normal_start=True, normal_end=True, sections=[
        dict(offset_mm=0, x_mm=0, y_mm=0, diameter_mm=20),
        dict(offset_mm=25, x_mm=0, y_mm=0, diameter_mm=14)])
    profiles.validate(spec)
    fid = profiles.build(doc, spec)["feature_id"]
    params = doc.feature(fid)["params"]
    assert params["start_cond"] == params["end_cond"] == "normal" and not doc.errors
