from types import SimpleNamespace

import pytest
from freeshape.document import Document
from lib_gab import ToolError

from freeshape_bridge import tools, verification as V


@pytest.fixture
def block():
    doc = Document()
    sketch = tools._rectangle(doc, "Top", 40, 20)
    depth = tools._extrusion(doc, sketch["feature_id"], 10)
    return SimpleNamespace(doc=doc, mode="idle"), depth["feature_id"], next(iter(doc.state.parts))


def test_measure_block(block):
    window, _, pid = block
    result = V.measure(window.doc, [pid], list(V.METRICS))
    assert result["solid_count"] == result["part_count"] == 1
    part, = result["parts"]
    assert part["part_id"] == pid
    assert part["volume_mm3"] == pytest.approx(8000)
    assert part["area_mm2"] == pytest.approx(2800)
    assert part["extent_mm"] == pytest.approx([40, 20, 10])
    assert part["valid"] and part["closed"]
    assert (part["face_count"], part["edge_count"]) == (6, 12)
    for ids in ([], ["missing"], [pid, pid]):
        with pytest.raises(ToolError):
            V.measure(window.doc, ids)


def test_revision_tracks_native_edits_and_replacement(block):
    window, fid, _ = block
    doc = window.doc
    revisions = [V.revision(doc)]
    for action in (lambda: tools._set_extrusion_depth(window, dict(document_id=doc.uid, feature_id=fid, depth_mm=12)),
                   doc.undo, doc.redo, lambda: doc.set_rollback(1)):
        action()
        revisions.append(V.revision(doc))
    assert len(set(revisions)) == len(revisions)
    other = Document()
    other.uid = doc.uid
    other._restore(doc._snapshot())
    other.rebuild()
    assert V.revision(other) != revisions[-1]
