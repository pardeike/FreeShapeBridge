"""40 × 20 enclosure, millimetres. A 2 mm base supports an 8 mm rim with
2 mm walls. The 3 mm lid rests on the rim at Z=10. Four Ø4 bosses at
X=6/34, Y=6/14 enter Ø4.5 blind pockets 1 mm deep. Require 0.2 clearance.
A boss top at Z=11.5 overlaps by 0.5. Z=10.75 leaves 0.25 axial and radial.
"""
from math import pi
from types import SimpleNamespace

import pytest
from freeshape.assembly import AssemblyDoc, translation
from freeshape.document import Document

from freeshape_bridge import assemblies, checked, clearance, polygons, tools, topology, verification

CENTERS = [(6, 6), (34, 6), (6, 14), (34, 14)]


def plate(depth):
    doc = Document()
    sid = tools._rectangle(doc, "Top", 40, 20)["feature_id"]
    tools._extrusion(doc, sid, depth)
    pid, = doc.state.parts
    return doc, pid


def build():
    base, bottom = plate(2)
    variable = tools._variable(base, "boss", "11.5 mm")["feature_id"]
    lid, cover = plate(3)
    for x, y in CENTERS:
        pin = tools._circle(base, "Top", x, y, 4)["feature_id"]
        tools._extrude_into_part(base, pin, "#boss", "add", bottom)
        hole = tools._circle(lid, "Top", x, y, 4.5)["feature_id"]
        tools._extrude_into_part(lid, hole, 1, "remove", cover)
    rim, wall = plate(8)
    sketch = polygons.create([[2, 2], [38, 2], [38, 18], [2, 18]], [0, 1, 2, 3], [])
    opening = tools._add_feature(rim, "sketch", plane={"kind": "std", "name": "Top"},
                                 sketch=sketch.to_dict())
    tools._extrude_into_part(rim, opening, 8, "remove", wall)
    return dict(base=base, rim=rim, lid=lid), variable


def verify(assembly, ids, expected, gap):
    report = clearance.check(assembly, ids, assemblies.revision(assembly), .2)
    assert not report["truncated"]
    lower, fit, upper = report["pairs"]
    assert lower["classification"] == upper["classification"] == "contact"
    assert fit["instance_ids"] == [ids[0], ids[2]]
    assert fit["classification"] == expected
    assert fit["gap_mm"] == pytest.approx(gap)
    return fit


def resolver(studios):
    def resolve(source):
        return studios[source["relpath"].split(".")[0]].state.parts[source["part"]]
    return resolve


def save_enclosure(tmp_path):
    studios, variable = build()
    base = studios["base"]
    assembly = AssemblyDoc()
    assembly.resolver = resolver(studios)
    ids = []
    for name, z in (("base", 0), ("rim", 2), ("lid", 10)):
        doc = studios[name]
        pid, = doc.state.parts
        path = tmp_path / f"{name}.fshape"
        source = dict(kind="studio", uid=doc.uid, part=pid, path=str(path), relpath=path.name)
        ids.append(assembly.insert(source, T=translation([0, 0, z])))

    assert verify(assembly, ids, "overlap", 0)["common_mm3"] == pytest.approx(8*pi)
    for name, radius in (("base", 2), ("lid", 2.25)):
        doc = studios[name]
        faces = topology.query(doc, next(iter(doc.state.parts)), kind="faces", surface="cylinder",
                               radius_mm=radius, parallel=[0, 0, 1])
        assert sorted(tuple(f["axis_point_mm"][:2]) for f in faces["items"]) == sorted(CENTERS)
    checked.apply(SimpleNamespace(doc=base, mode="idle"), dict(
        document_id=base.uid, if_revision=verification.revision(base), operation="feature/set_variable",
        args=dict(feature_id=variable, expression="10.75 mm"), expect=dict(volume_mm3=1600+140*pi)))
    assembly.refresh()
    verify(assembly, ids, "clear", .25)
    for name, doc in studios.items():
        doc.save(str(tmp_path / f"{name}.fshape"))
    path = str(tmp_path / "enclosure.fasm")
    assembly.save(path)
    return variable


def test_enclosure(tmp_path):
    variable = save_enclosure(tmp_path)
    path = str(tmp_path / "enclosure.fasm")
    studios = {name: Document.load(str(tmp_path / f"{name}.fshape")) for name in ("base", "rim", "lid")}
    assembly = AssemblyDoc.load(path, resolver=resolver(studios))
    ids = [row["id"] for row in assembly.instances]
    verify(assembly, ids, "clear", .25)
    base = studios["base"]
    feature = base.feature(variable).copy()
    feature["params"] = dict(feature["params"], expr="10.9 mm")
    base.replace_feature(feature)
    assert verification.measure(base)["volume_mm3"] == pytest.approx(1600+142.4*pi)
    assembly.refresh()
    verify(assembly, ids, "insufficient_gap", .1)
