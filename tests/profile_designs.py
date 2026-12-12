"""Headless design briefs. All modelling and edits go through the public MCP tools."""
import shutil

import pytest
from freeshape import kernel as K


def verify_designs(tool, tmp_path, verify_mesh):
    def box(x, y, z, w, h, r=0):
        return dict(x_mm=x, y_mm=y, offset_mm=z, width_mm=w, height_mm=h, radius_mm=r)

    def circle(x, y, z, d):
        return dict(x_mm=x, y_mm=y, offset_mm=z, diameter_mm=d)

    def build(sections, depth=None, op="new", target=None, plane="Top"):
        spec = dict(plane=plane, operation=op, sections=sections if depth is None else [sections])
        if target:
            spec["part_id"] = target
        if depth is not None:
            spec.update(depth_mm=abs(depth), reverse=depth < 0)
        result = tool("freeshape_feature_profile_solid", document_id=doc_id,
                      if_revision=tool("freeshape_document_inspect")["revision"], profile=spec)
        assert not result["errors"]
        return result["part_id"]

    jobs = []
    for name, variable, initial, final in (("Housing", "case_length", 80, 84),
                                           ("Clip", "mount", 3.2, 4), ("Buds", "rise", 14, 16)):
        doc_id = tool("freeshape_document_new", kind="studio", name=name)["document_id"]
        driver = tool("freeshape_feature_add_variable", document_id=doc_id, name=variable,
                      expression=f"{initial} mm")["feature_id"]
        if name == "Housing":
            base = build(box(0, 0, 0, "#case_length", 50, 4), 24)
            build(box(2, 2, 2.4, "#case_length - 4 mm", 46, 2), 24, "remove", base)
            build(box(12, 8, 1, 12, 6), -4, "remove", base, "Front")
            lid = build(box(0, 0, 24, "#case_length", 50, 4), 2)
            build(box(2.3, 2.3, 24, "#case_length - 4.6 mm", 45.4, 1.7), -3, "add", lid)
        elif name == "Clip":
            base = build(box(0, 0, 0, 30, 14, 1), 5)
            build(box(12, 0, 5, 16, 14, 2), 5, "add", base)
            build(circle(6, 7, -1, "#mount"), 7, "remove", base)
            build(circle(20, 8, 1, 6), -16, "remove", base, "Front")
            build(box(17, 8, 1, 6, 3), -16, "remove", base, "Front")
        else:
            base = build([box(8, 8, 0, 46, 32, 10), box(2, 2, 7, 58, 44, 16),
                          box(0, 0, 14, 62, 48, 18)])
            build(circle(31, 7, 1, 2), -4, "remove", base, "Front")
            lid = build([box(0, 0, 14, 62, 48, 18),
                         box(2, 2, "14 mm + #rise / 2", 58, 44, 16),
                         box(8, 8, "14 mm + #rise", 46, 32, 10)])
            build(box(26, 22, "14 mm + #rise", 10, 4, 1.8), -1, "remove", lid)
        saved = tool("freeshape_document_save_new", document_id=doc_id, filename=name+".fshape")
        first = verify_design(tool, tmp_path, name, doc_id, initial, "original", verify_mesh)
        shutil.copy(tmp_path / saved["filename"], tmp_path / (name+"-original.fshape"))
        jobs.append((name, doc_id, saved, driver, final, first))

    tool("games_kill", gameId="freeshape")
    tool("games_start", gameId="freeshape", timeout=15)
    for name, doc_id, saved, driver, final, first in jobs:
        reopened = tool("freeshape_document_open_studio", filename=saved["filename"])
        assert reopened["document_id"] == doc_id
        change = tool("freeshape_document_apply", document_id=doc_id, if_revision=reopened["revision"],
                      operation="feature/set_variable", args=dict(feature_id=driver, expression=f"{final} mm"))
        assert not change["errors"]
        updated = tool("freeshape_document_save", document_id=doc_id, **saved)
        assert len(updated["features"]) == len(reopened["features"])
        last = verify_design(tool, tmp_path, name, doc_id, final, "edited", verify_mesh)
        assert [p["part_id"] for p in first] == [p["part_id"] for p in last]
        if name == "Buds":
            assert last[0]["volume_mm3"] == pytest.approx(first[0]["volume_mm3"])


def verify_design(tool, folder, name, doc_id, value, version, verify_mesh):
    def section(ids, z, plane="Top"):
        return tool("freeshape_geometry_section", document_id=doc_id, part_ids=ids,
                    plane=plane, offset_mm=z)

    def coordinates(part, axis):
        return sorted({round(line["start_mm"][axis], 5) for line in part["curves"]
                       if line["kind"] == "line" and
                       abs(line["start_mm"][axis]-line["end_mm"][axis]) < 1e-6})

    parts = tool("freeshape_geometry_measure", document_id=doc_id, metrics=["valid", "closed"])["parts"]
    ids = [p["part_id"] for p in parts]
    if name == "Housing":
        expected = [[value, 50, 24], [value, 50, 5]]
        fit = section(ids, 22)
        assert fit["outline_gap_mm"] == pytest.approx(.30)
        wall, plug = fit["parts"]
        for axis, span in enumerate([value, 50]):
            assert coordinates(wall, axis) == [0, 2, span-2, span]
            assert coordinates(plug, axis) == [2.3, span-2.3]
        opening = section(ids[:1], -1, "Front")["parts"][0]
        assert {12, 24} <= set(coordinates(opening, 0))
        assert {8, 14} <= set(coordinates(opening, 2))
        assert 2.4 in coordinates(section(ids[:1], -25, "Front")["parts"][0], 2)
    elif name == "Clip":
        expected = [[30, 14, 10]]
        bore = tool("freeshape_geometry_passage", document_id=doc_id, part_id=ids[0],
                    start_mm=[6, 7, -1], end_mm=[6, 7, 11], radius_mm=value/2-.01)
        assert bore["through_verified"]
        hole, = [c for c in section(ids, 3)["parts"][0]["curves"]
                 if c.get("center_mm") == pytest.approx([6, 7, 3])]
        assert hole["radius_mm"] == pytest.approx(value/2)
        saddle = section(ids, -7, "Front")["parts"][0]
        arc = next(c for c in saddle["curves"] if "radius_mm" in c)
        assert arc["center_mm"] == pytest.approx([20, 7, 8])
        assert arc["radius_mm"] == pytest.approx(3)
        assert {17, 23} <= set(coordinates(saddle, 0))
    else:
        expected = [[62, 48, 14], [62, 48, value]]
        assert parts[1]["min_mm"][2] == pytest.approx(14)
        status = section(ids[:1], -2.5, "Front")["parts"][0]
        assert any(c.get("radius_mm") == pytest.approx(1) and c["center_mm"] == pytest.approx([31, 2.5, 7])
                   for c in status["curves"])
        notch = section(ids[1:], 14+value-.5)["parts"][0]
        assert {26, 36} <= set(coordinates(notch, 0))
        assert {22, 26} <= set(coordinates(notch, 1))

    prefix = f"{name}-{version}"
    tool("freeshape_geometry_preview", document_id=doc_id, view="isometric",
         part_ids=ids, filename=prefix+".png")
    assert len(parts) == len(expected)
    for i, part in enumerate(parts):
        assert part["valid"] and part["closed"] and part["solid_count"] == 1
        assert part["extent_mm"] == pytest.approx(expected[i], abs=1e-5)
        stem = prefix + ("-lid" if i else "-base")
        for ext in (".step", ".stl"):
            tool("freeshape_exchange_export_part", document_id=doc_id, part_id=ids[i], filename=stem+ext)
        solid, = K.import_step(str(folder / (stem+".step")))
        assert K.is_valid(solid)
        assert K.volume(solid) == pytest.approx(part["volume_mm3"], rel=.001)
        mesh = (folder / (stem+".stl")).read_bytes()
        assert len(mesh) == 84 + 50 * int.from_bytes(mesh[80:84], "little")
        verify_mesh(mesh, part["volume_mm3"], rel=.005)
    return parts
