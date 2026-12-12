import numpy as np
import pytest

from freeshape.assembly import AssemblyDoc, translation
from freeshape.document import Document
from freeshape import kernel as K
from lib_gab import ToolError

from freeshape_bridge import assemblies


def chain():
    studio = Document()
    feature = studio.make_feature("import")
    geometry = K._local_cylinder(2, 0, 4)
    brep, meta = K.pack_import([(geometry, "Link", None, None)])
    feature["params"].update(brep=brep, meta=meta)
    studio.add_feature(feature)
    part = next(iter(studio.state.parts.values()))
    doc = AssemblyDoc()
    doc.resolver = lambda source: part
    ids = [doc.insert({"kind": "studio", "part": part.id}, T=translation([20*i, 0, 0]))
           for i in range(4)]
    joints = []
    for a, b in zip(ids, ids[1:]):
        mate = doc.make_mate("revolute")
        mate.update(flip=True,
                    a={"inst": a, "frame": {"o": [20, 0, 0], "x": [1, 0, 0], "z": [0, 0, 1]}},
                    b={"inst": b, "frame": {"o": [0, 0, 0], "x": [1, 0, 0], "z": [0, 0, 1]}})
        doc.add_mate(mate)
        joints.append(mate["id"])
    assert not doc.errors and doc.dof == 3
    return doc, ids, joints


def relative(doc, a, b):
    return np.linalg.inv(doc.T(a)) @ doc.T(b)


def test_isolated_turn_preserves_the_other_hinge_angles():
    doc, ids, joints = chain()
    before = {iid: doc.T(iid).copy() for iid in ids}
    assemblies.turn_revolute_isolated(doc, joints[1], 90, assemblies.revision(doc))
    assert doc.dof == 3 and not doc.errors
    np.testing.assert_allclose(doc.T(ids[0]), before[ids[0]], atol=1e-8)
    np.testing.assert_allclose(doc.T(ids[1]), before[ids[1]], atol=1e-8)
    np.testing.assert_allclose(doc.T(ids[3])[:3, 3], [40, 20, 0], atol=1e-8)
    np.testing.assert_allclose(relative(doc, *ids[2:]), translation([20, 0, 0]), atol=1e-8)
    doc.undo()
    for iid, transform in before.items():
        np.testing.assert_allclose(doc.T(iid), transform, atol=1e-8)


def test_isolated_turn_rejects_a_closed_loop_without_mutating():
    doc, ids, joints = chain()
    closure = doc.make_mate("fastened")
    closure.update(flip=True,
                   a={"inst": ids[0], "frame": {"o": [60, 0, 0], "x": [1, 0, 0], "z": [0, 0, 1]}},
                   b={"inst": ids[-1], "frame": {"o": [0, 0, 0], "x": [1, 0, 0], "z": [0, 0, 1]}})
    doc.add_mate(closure)
    assert not doc.errors
    revision = assemblies.revision(doc)
    with pytest.raises(ToolError, match="closed mate loop"):
        assemblies.turn_revolute_isolated(doc, joints[1], 90, revision)
    assert assemblies.revision(doc) == revision


def test_isolated_slide_carries_downstream_hinge_and_preserves_its_pose():
    doc, ids, joints = chain()
    mate = doc.mate(joints[1])
    mate["type"] = "slider"
    for side in ("a", "b"):
        mate[side]["frame"].update(x=[0, 1, 0], z=[1, 0, 0])
    assert doc.solve()
    before = {iid: doc.T(iid).copy() for iid in ids}
    revision = assemblies.revision(doc)
    assemblies.slide_isolated(doc, joints[1], -12, revision)
    assert doc.dof == 3 and not doc.errors
    for iid in ids[:2]:
        np.testing.assert_allclose(doc.T(iid), before[iid], atol=1e-8)
    for iid in ids[2:]:
        np.testing.assert_allclose(doc.T(iid), translation([-12, 0, 0]) @ before[iid], atol=1e-8)
    with pytest.raises(ToolError, match="assembly changed"):
        assemblies.slide_isolated(doc, joints[1], 12, revision)
    doc.undo()
    for iid in ids:
        np.testing.assert_allclose(doc.T(iid), before[iid], atol=1e-8)


def test_pair_clearance_and_rotation():
    from freeshape_bridge import clearance, tools
    from freeshape.assembly import rot_about

    studio = Document()
    sketch = tools._rectangle(studio, "Top", 10, 10)
    tools._extrusion(studio, sketch["feature_id"], 10)
    part = next(iter(studio.state.parts.values()))
    doc = AssemblyDoc()
    doc.resolver = lambda source: part
    ids = [doc.insert({"kind": "studio", "part": part.id}, T=translation([i*20, 0, 0])) for i in range(2)]
    for x, expected, gap in [(9, "overlap", 0), (10, "contact", 0),
                             (10.1, "insufficient_gap", .1), (10.3, "clear", .3)]:
        doc.instance(ids[1])["T"] = translation([x, 0, 0]).tolist()
        report = clearance.check(doc, ids, assemblies.revision(doc), .2)
        pair, = report["pairs"]
        assert pair["classification"] == expected
        assert pair["gap_mm"] == pytest.approx(gap)
        assert pair["common_mm3"] == pytest.approx(100 if x == 9 else 0)
    asymmetric = Document()
    sid = tools._rectangle(asymmetric, "Top", 5, 2)["feature_id"]
    tools._extrusion(asymmetric, sid, 10)
    doc.parts[ids[1]] = next(iter(asymmetric.state.parts.values()))
    pose = translation([11, 0, 0]) @ rot_about(np.array([0.,0.,1.]), np.pi/2, np.zeros(3))
    doc.instance(ids[1])["T"] = pose.tolist()
    result = clearance.check(doc, ids, assemblies.revision(doc), .2)
    assert result["pairs"][0]["common_mm3"] == pytest.approx(50)
    assert not clearance.check(doc, ids, assemblies.revision(doc), .2, exclude=[ids])["pairs"]
    doc.errors[ids[1]] = "unresolved"
    assert clearance.check(doc, ids, assemblies.revision(doc), .2)["pairs"][0]["classification"] == "indeterminate"


def test_clearance_samples_leave_pose_alone():
    from freeshape_bridge import clearance
    doc, ids, mates = chain()
    before = doc._snapshot()
    results = clearance.check(doc, ids, assemblies.revision(doc), .2,
                              mate_id=mates[1], angles_degrees=[0, 45, 90], limit=2)
    assert [row["angle_degrees"] for row in results["samples"]] == [0,45,90]
    assert all(row["truncated"] for row in results["samples"])
    assert doc._snapshot() == before
