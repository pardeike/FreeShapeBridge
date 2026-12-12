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


def request(window, fid, pid):
    return dict(document_id=window.doc.uid, if_revision=V.revision(window.doc),
                operation="feature/set_extrusion_depth", args=dict(feature_id=fid, depth_mm=12),
                delta=True, expect=dict(part_count=1, solid_count=1, no_new_errors=True,
                    parts=[dict(part_id=pid, extent_mm=[40, 20, 12], volume_mm3=9600, valid=True)]))


def test_checked_edit_recovery(block):
    import json
    from freeshape_bridge import checked
    window, fid, pid = block
    doc = window.doc
    args = request(*block)
    undo = list(doc._undo)
    args["expect"]["parts"][0]["volume_mm3"] = 9500
    with pytest.raises(ToolError) as failure:
        checked.apply(window, args)
    detail = json.loads(str(failure.value).split(" | ")[1])
    assert detail["code"] == "EXPECTATION_FAILED" and detail["mutation"] == "rejected"
    assert detail["actual"] == pytest.approx(9600) and detail["expected"] == 9500
    assert detail["revision"] == args["if_revision"] and doc._undo == undo
    args["expect"]["parts"][0]["volume_mm3"] = 9600
    result = checked.apply(window, args)
    assert result["delta"]["changed"][0]["volume_mm3"] == pytest.approx(1600)
    assert len(doc._undo) == len(undo) + 1
    with pytest.raises(ToolError, match="STALE_REVISION"):
        checked.apply(window, args)
    args["if_revision"] = result["revision"]
    assert checked.apply(window, args)["mutation"] == "unchanged"
    doc.undo()
    assert V.measure(doc)["volume_mm3"] == pytest.approx(8000)


@pytest.mark.parametrize("bad", [
    {}, {"parts": []}, {"part_count": True}, {"volume_mm3": float("inf")},
    {"volume_mm3": float("nan")}, {"volume_mm3": {"min": 2, "max": 1}},
    {"parts": [{"part_id": "part", "extent_mm": [1, 2]}]}, {"bogus": 1},
    {"solid_count": 1, "tolerance": {"relative": -1}},
])
def test_bad_predicates_precede_mutation(block, bad):
    from freeshape_bridge import checked
    window, _, _ = block
    revision = V.revision(window.doc)
    with pytest.raises(ToolError):
        checked.apply(window, dict(request(*block), expect=bad))
    assert V.revision(window.doc) == revision


def test_checked_build_and_ranges():
    from freeshape_bridge import checked
    doc = Document()
    window = SimpleNamespace(doc=doc, mode="idle")
    def edit(operation, args, expect):
        return checked.apply(window, dict(document_id=doc.uid, operation=operation,
                             if_revision=V.revision(doc), args=args, expect=expect))
    sketch = edit("sketch/add_rectangle", dict(plane="Top", width_mm=40, height_mm=20), {"part_count": 0})
    add = edit("feature/add_extrusion", dict(sketch_id=sketch["feature_id"], depth=10),
               dict(volume_change_mm3={"min": 7999, "max": 8001}))
    assert add["measurements"]["volume_mm3"] == pytest.approx(8000)
    assert len(doc.features) == 2


def test_measure_failure_and_manual_edit(block, monkeypatch):
    from freeshape_bridge import checked
    window, fid, _ = block
    doc = window.doc
    args = request(*block)
    with monkeypatch.context() as patch:
        def broken(*args):
            raise RuntimeError("injected")
        patch.setattr(V, "part_metrics", broken)
        with pytest.raises(ToolError, match="MEASUREMENT_FAILED"):
            checked.apply(window, args)
    assert V.revision(doc) == args["if_revision"]
    doc.feature(fid)["params"]["depth"] = 11
    doc.rebuild()
    with pytest.raises(ToolError, match="STALE_REVISION"):
        checked.apply(window, args)
    assert V.measure(doc)["volume_mm3"] == pytest.approx(8800)


def test_replacement_and_busy_guards(block):
    from freeshape_bridge import checked
    window, _, _ = block
    args = request(*block)
    window.mode = "sketch"
    with pytest.raises(ToolError, match="BUSY"):
        checked.apply(window, args)
    window.mode = "idle"
    replacement = Document()
    replacement.uid = window.doc.uid
    replacement._restore(window.doc._snapshot())
    replacement.rebuild()
    window.doc = replacement
    with pytest.raises(ToolError, match="STALE_REVISION"):
        checked.apply(window, args)
    assert not replacement.can_undo()


def test_checked_variable_rejects_broken_downstream():
    from freeshape_bridge import checked
    doc = Document()
    window = SimpleNamespace(doc=doc, mode="idle")
    variable = tools._variable(doc, "height", "10 mm")
    sketch = tools._rectangle(doc, "Top", 40, 20)
    tools._extrusion(doc, sketch["feature_id"], "#height")
    args = dict(document_id=doc.uid, operation="feature/set_variable", if_revision=V.revision(doc),
                args={"feature_id": variable["feature_id"], "expression": "0 mm"})
    with pytest.raises(ToolError, match="REBUILD_FAILED"):
        checked.apply(window, args)
    assert V.revision(doc) == args["if_revision"]


def test_probe_isolation_and_order(tmp_path):
    from freeshape_bridge import trials
    doc = Document()
    window = SimpleNamespace(doc=doc, mode="idle")
    variable = tools._variable(doc, "height", "10 mm")
    sketch = tools._rectangle(doc, "Top", 40, 20)
    tools._extrusion(doc, sketch["feature_id"], "#height")
    doc.save(str(tmp_path / "source.fshape"))
    tools._variable(doc, "spare", "3 mm")
    doc.undo()

    def snapshot():
        return (doc._snapshot(), V.revision(doc), list(doc._undo), list(doc._redo),
                doc.dirty, dict(doc._cache), list(doc.versions), (tmp_path / "source.fshape").read_bytes())

    before = snapshot()
    cases = [dict(name=str(n), overrides={variable["feature_id"]: str(n)},
                  expect={"volume_mm3": n * 800}) for n in (8, 10, 12)]
    cases.insert(1, dict(name="bad", overrides={variable["feature_id"]: "#missing"}))
    cases.insert(3, dict(name="zero", overrides={variable["feature_id"]: "0 mm"}))
    args = dict(document_id=doc.uid, if_revision=V.revision(doc), cases=cases)
    result = trials.probe(window, args)
    assert not result["all_passed"]
    assert [row["passed"] for row in result["cases"]] == [True, False, True, False, True]
    assert [row["measurements"]["volume_mm3"] for row in result["cases"] if row["passed"]] == pytest.approx([6400,8000,9600])
    assert snapshot() == before
    reverse = trials.probe(window, dict(args, cases=cases[::-1]))
    assert reverse["cases"][::-1] == result["cases"]
    assert snapshot() == before
    with pytest.raises(ToolError, match="CANCELLED"):
        trials.probe(window, args, cancelled=lambda: True)
    assert snapshot() == before


def test_probe_validates_all_cases_and_skips_extensions(monkeypatch):
    from freeshape_bridge import trials
    doc = Document()
    window = SimpleNamespace(doc=doc, mode="idle")
    a = tools._variable(doc, "a", "10 mm")["feature_id"]
    b = tools._variable(doc, "b", "#a * 2")["feature_id"]
    doc.set_configs([dict(name="normal"), dict(name="fixed", vars={"a": "2 mm"})])
    case = dict(name="both", overrides={a: "3 mm", b: "#a * 4"})
    args = dict(document_id=doc.uid, if_revision=V.revision(doc),
                cases=[case, dict(case, name="conflict", configuration="fixed")])
    good, conflict = trials.probe(window, args)["cases"]
    assert good["variables"] == {"a": 3, "b": 12}
    assert not conflict["passed"] and "Conflicting" in conflict["reason"]
    assert doc.active_config() == "normal" and doc.state.vars["b"] == 20
    with monkeypatch.context() as patch:
        patch.setattr(trials, "run_case", lambda *args: pytest.fail("ran invalid envelope"))
        with pytest.raises(ToolError):
            trials.probe(window, dict(args, cases=[case, case]))
    for kind in ("plugin:unknown", "derived"):
        doc.features.append(dict(type=kind, id="F99", params={}))
        unsupported = trials.probe(window, dict(args, if_revision=V.revision(doc)))
        assert all("UNSUPPORTED" in row["reason"] for row in unsupported["cases"])
        doc.features.pop()


def test_hole_positions_passage_and_paging(block):
    from math import pi
    from freeshape_bridge import topology
    window, _, pid = block
    doc = window.doc
    points = [(6, 6), (34, 6), (6, 14), (34, 14)]
    for x, y in points:
        sid = tools._circle(doc, "Top", x, y, 4)["feature_id"]
        tools._through_hole(doc, sid, 4)
    baseline = V.measure(doc)
    assert baseline["volume_mm3"] == pytest.approx(8000 - 160*pi)
    options = dict(part_id=pid, kind="faces", surface="cylinder", parallel=[0, 0, 1],
                   radius_mm=2, tolerance_mm=.01, limit=2)
    first = topology.query(doc, **options)
    assert first["truncated"] and first["total"] == 4
    second = topology.query(doc, **options, cursor=first["cursor"])
    assert not second["truncated"]
    faces = first["items"] + second["items"]
    assert sorted(tuple(f["axis_point_mm"][:2]) for f in faces) == sorted(points)
    for x, y in points:
        assert topology.passage(doc, pid, [x, y, -1], [x, y, 11], 1.99)["through_verified"]
    outside = topology.passage(doc, pid, [45, 6, -1], [45, 6, 11], 1)
    assert outside["clear"] and not outside["through_verified"]
    assert not topology.passage(doc, pid, [6, 6, 1], [6, 6, 5], 1)["through_verified"]
    assert not topology.passage(doc, pid, [15, 10, -1], [15, 10, 11], 1)["clear"]
    assert topology.sketch(doc, sid)["degrees_of_freedom"] == 0
    doc.undo()
    doc.undo()
    sid = tools._circle(doc, "Top", 32, 14, 4)["feature_id"]
    tools._through_hole(doc, sid, 4)
    assert V.measure(doc)["volume_mm3"] == pytest.approx(baseline["volume_mm3"])
    assert not topology.passage(doc, pid, [34, 14, -1], [34, 14, 11], 1)["clear"]
    with pytest.raises(ToolError, match="STALE"):
        topology.query(doc, **options, cursor=first["cursor"])


def test_batch_prefix_and_recovery():
    from freeshape_bridge import batch
    doc = Document()
    window = SimpleNamespace(doc=doc, mode="idle")
    rectangle = dict(operation="sketch/add_rectangle", args=dict(plane="Top", width_mm=40, height_mm=20))
    extrusion = dict(operation="feature/add_extrusion", args=dict(sketch_id={"from_step": 0}, depth=10))
    args = dict(document_id=doc.uid, if_revision=V.revision(doc), steps=[rectangle, extrusion])
    for bad in (dict(operation="document/batch", args={}), dict(operation="feature/add_extrusion",
                args=dict(sketch_id={"from_step": 2}, depth=10)), dict(rectangle, extra=1)):
        with pytest.raises(ToolError):
            batch.run(window, dict(args, steps=[rectangle, bad]))
        assert not doc.features
    impossible = dict(extrusion, args=dict(sketch_id={"from_step": 0}, depth="#absent"))
    with pytest.raises(ToolError) as failure:
        batch.run(window, dict(args, steps=[rectangle, impossible, extrusion]))
    assert failure.value.detail["committed"] == [0] and failure.value.detail["skipped"] == [2]
    assert len(doc.features) == 1
    doc.undo()
    result = batch.run(window, dict(args, if_revision=V.revision(doc)))
    assert result["committed"] == [0,1] and "delta" in result["steps"][1]
    assert V.measure(doc)["volume_mm3"] == pytest.approx(8000)


def test_offscreen_preview(block, tmp_path, monkeypatch):
    from PySide6.QtGui import QImage
    from freeshape_bridge import preview
    monkeypatch.setenv("FREESHAPE_BRIDGE_DIRECTORY", str(tmp_path))
    window, _, pid = block
    before = V.revision(window.doc)
    for name in ("front", "right", "top", "isometric"):
        preview.render(window.doc, [pid], name, name+".png")
        image = QImage(str(tmp_path / (name+".png")))
        assert image.width() == 512 and image.height() == 512
        assert image.pixel(0,0) != image.pixel(256,256)
    with pytest.raises(ToolError, match="already exists"):
        preview.render(window.doc, [pid], "top", "top.png")
    assert V.revision(window.doc) == before


def test_adjacency_and_compound(block):
    from freeshape import kernel as K
    from freeshape_bridge import topology
    window, _, pid = block
    faces = topology.query(window.doc, pid, "faces")["items"]
    assert len(faces) == 6 and all(len(set(f["adjacent_faces"])) == 4 for f in faces)
    other = K.cylinder([50, 0, 0], [0, 0, 1], 2, 4)
    shape = K.compound([window.doc.state.parts[pid].shape, other])
    metrics = V.part_metrics(SimpleNamespace(id="two", shape=shape), ["closed", "valid"])
    assert metrics["solid_count"] == 2 and metrics["closed"] and metrics["valid"]
    with pytest.raises(ToolError, match="Invalid"):
        topology.query(window.doc, pid, "edges", length_mm=float("inf"))


def test_typed_edit_reference(block):
    from freeshape_bridge import batch
    window, _, _ = block
    steps = [
        dict(operation="sketch/add_rectangle", args=dict(plane="Top", width_mm=40, height_mm=20)),
        dict(operation="feature/add_extrusion", args=dict(sketch_id={"from_step": 0}, depth=10)),
        dict(operation="feature/set_extrusion_depth", args=dict(feature_id={"from_step": 0}, depth_mm=12)),
    ]
    with pytest.raises(ToolError, match="prior source"):
        batch.preflight(steps)
    steps[2]["args"]["feature_id"]["from_step"] = 1
    result = batch.run(window, dict(document_id=window.doc.uid, if_revision=V.revision(window.doc), steps=steps))
    assert result["steps"][2]["delta"]["changed"][0]["volume_mm3"] == pytest.approx(1600)


def test_stale_edges_after_undo_and_sheet_measurement(block):
    import json
    from freeshape_bridge import geometry
    window, fid, pid = block
    doc = window.doc
    old = geometry.list_edges(doc, pid)["edges"][0]["edge_id"]
    tools._depth(doc, fid, 12)
    doc.undo()
    current = geometry.list_edges(doc, pid)["edges"][0]["edge_id"]
    with pytest.raises(ToolError) as error:
        geometry.edge_references(doc, pid, [old])
    refresh = json.loads(str(error.value).split(" | ")[1])
    assert refresh["truncated"] and len(refresh["candidates"]) == 8
    assert geometry.edge_references(doc, pid, [current])
    sheet = Document()
    sketch = tools._rectangle(sheet, "Top", 40, 20)
    tools._add_sheet_base(sheet, sketch["feature_id"], 1, 1, .4)
    assert V.measure(sheet)["volume_mm3"] == pytest.approx(800)


def test_failed_live_measurement_reports_commit(block, monkeypatch):
    from freeshape_bridge import checked
    window, _, _ = block
    args = request(*block)
    measure = V.measure

    def fail_live(doc, **kwargs):
        if doc is window.doc and V.revision(doc) != args["if_revision"]:
            raise ToolError("MEASUREMENT_FAILED after commit")
        return measure(doc, **kwargs)

    monkeypatch.setattr(V, "measure", fail_live)
    with pytest.raises(checked.EditError) as error:
        checked.apply(window, args)
    assert error.value.detail["mutation"] == "committed"
    assert measure(window.doc)["volume_mm3"] == pytest.approx(9600)


def test_trial_configuration_baseline_and_exception(monkeypatch):
    from freeshape import kernel as K
    from freeshape_bridge import trials
    doc = Document()
    tools._variable(doc, "offset", "0 mm")
    fid = tools._variable(doc, "height", "10 mm")["feature_id"]
    sketch = tools._rectangle(doc, "Top", 40, 20)
    tools._extrusion(doc, sketch["feature_id"], "#offset + #height")
    doc.set_configs([dict(name="plain"), dict(name="tall", vars={"offset": "5 mm"})])
    window = SimpleNamespace(doc=doc, mode="idle", selection=["F1"])
    case = dict(name="long", overrides={fid: "12 mm"}, configuration="tall",
                expect=dict(volume_change_mm3=1600, volume_mm3=13600))
    args = dict(document_id=doc.uid, if_revision=V.revision(doc), cases=[case])
    assert trials.probe(window, args)["all_passed"]
    original = K._VOLUME_CACHE
    before = doc._snapshot(), list(doc._undo), list(doc._redo), doc.dirty, V.revision(doc)

    def fail(scratch):
        assert scratch is not doc and K._VOLUME_CACHE is not original
        raise RuntimeError("injected trial failure")

    monkeypatch.setattr(Document, "rebuild", fail)
    result = trials.probe(window, args)
    assert result["cases"][0]["reason"] == "injected trial failure"
    assert K._VOLUME_CACHE is original and window.selection == ["F1"]
    assert before == (doc._snapshot(), doc._undo, doc._redo, doc.dirty, V.revision(doc))


def test_profile_undo_and_rejected_edits(block):
    from freeshape_bridge import checked, topology
    window, _, pid = block
    doc = window.doc
    before = V.revision(doc)
    row = dict(x_mm=4, y_mm=4, offset_mm=12, diameter_mm=4)
    profile = dict(plane="Top", operation="remove", sections=[row], part_id=pid, depth_mm=15)
    request = dict(document_id=doc.uid, if_revision=before, operation="feature/profile_solid",
                   args=dict(profile=profile))
    with pytest.raises(ToolError, match="Cut misses"):
        checked.apply(window, request)
    assert V.revision(doc) == before
    profile["reverse"] = True
    with pytest.raises(ToolError, match="EXPECTATION_FAILED"):
        checked.apply(window, dict(request, expect=dict(volume_mm3=8000)))
    assert V.revision(doc) == before
    change = checked.apply(window, request)
    assert len(change["feature_ids"]) == 3 and change["part_id"] == pid
    doc.undo()
    assert V.measure(doc)["volume_mm3"] == pytest.approx(8000)
    assert all(not doc.feature(fid) for fid in change["feature_ids"])
    with pytest.raises(ToolError, match="No section"):
        topology.section(doc, [pid], "Top", 42)


def test_profile_loft_validation_and_variable_edit(block):
    from freeshape_bridge import checked
    window, _, _ = block
    doc = window.doc
    driver = tools._variable(doc, "span", "15 mm")
    row = dict(x_mm=0, y_mm=0, offset_mm=12, width_mm="#span", height_mm=10, radius_mm=2)
    profile = dict(plane="Top", operation="new", sections=[row, dict(row)])
    request = dict(document_id=doc.uid, if_revision=V.revision(doc), operation="feature/profile_solid",
                   args=dict(profile=profile))
    with pytest.raises(ToolError, match="Order loft"):
        checked.apply(window, request)
    row["offset_mm"] = 11
    row["radius_mm"] = 5
    with pytest.raises(ToolError, match="radius"):
        checked.apply(window, request)
    row["radius_mm"] = 2
    result = checked.apply(window, request)
    edit = checked.apply(window, dict(document_id=doc.uid, if_revision=result["revision"],
                         operation="feature/set_variable",
                         args=dict(feature_id=driver["feature_id"], expression="60 mm")))
    assert edit["measurements"]["parts"][-1]["extent_mm"] == pytest.approx([60, 10, 1], abs=1e-5)
