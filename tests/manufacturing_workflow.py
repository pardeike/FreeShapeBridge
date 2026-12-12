"""Public tool workflows, gated on the installed FreeShape feature set."""
import pytest
from freeshape import kernel as K, features as F, sketch_ops
from freeshape.document import Document


def verify_manufacturing(tool, folder):
    def new(name):
        return tool("freeshape_document_new", kind="studio", name=name)["document_id"]

    def call(name, /, **kwargs):
        return tool("freeshape_"+name, document_id=uid, **kwargs)

    uid = new("Beam")
    sketch = call("sketch_add_rectangle", plane="Top", width_mm=40, height_mm=10)
    beam = call("feature_add_extrusion", sketch_id=sketch["feature_id"], depth=10)
    pid = beam["parts"][0]["id"]
    call("view_save", name="Oblique", direction=[1, -3, 2])
    assert call("view_list")["names"] == ["Oblique"]
    call("geometry_preview", part_ids=[pid], view="named:Oblique", filename="beam.png")
    call("document_save_new", filename="beam.fshape")
    assert "Oblique" in Document.load(str(folder/"beam.fshape")).named_views
    if hasattr(K, "export_brep"):
        from importlib.util import find_spec
        if find_spec("freeshape.simulation"):
            ends = call("geometry_topology", part_id=pid, kind="faces", parallel=[1, 0, 0])["items"]
            left, right = sorted(ends, key=lambda f: f["centroid_mm"][0])
            setup = dict(part_id=pid, fixed_faces=[left["face_id"]], loaded_faces=[right["face_id"]],
                         material="Steel S235", mesh_size_mm=4)
            stress = call("simulation_stress", **setup, force_n=[100, 0, 0])
            assert stress["max_displacement_mm"] == pytest.approx(40/210000, rel=.05)
            heat = call("simulation_heat", **setup, fixed_c=20, power_w=1)
            assert heat["max_c"] == pytest.approx(28, abs=.05)
            assert heat["revision"] == stress["revision"]
    if hasattr(K, "import_stl"):
        call("exchange_export_part", part_id=pid, filename="beam.stl")
        uid = new("Mesh")
        mesh = call("exchange_import_stl", filename="beam.stl")
        assert mesh["bodies"] == [dict(solid_count=1, valid=True)]
        assert call("geometry_measure")["volume_mm3"] == pytest.approx(4000)
    if hasattr(F, "nut_dims") and "scope" in F.default_params("hole"):
        uid = new("Nut trap")
        block = call("sketch_add_rectangle", plane="Top", width_mm=30, height_mm=30)
        body = call("feature_add_extrusion", sketch_id=block["feature_id"], depth=12)
        seed = call("sketch_add_circle", plane="Top", center_x_mm=15, center_y_mm=15, diameter_mm=3)
        drilled = call("feature_fastener_holes", sketch_id=seed["feature_id"], part_id=body["parts"][0]["id"],
                       size="M3", style="counterbore", nut="hex", nut_clearance_mm=.15)
        assert drilled["diameter_mm"] == pytest.approx(3.4)
        assert drilled["pocket_width_mm"] == pytest.approx(5.8)
        assert drilled["pocket_depth_mm"] == pytest.approx(2.55)
    if "thread" in F.RUNNERS:
        uid = new("Stud")
        circle = call("sketch_add_circle", plane="Top", center_x_mm=0, center_y_mm=0, diameter_mm=6)
        rod = call("feature_add_extrusion", sketch_id=circle["feature_id"], depth=8)
        pid = rod["parts"][0]["id"]
        side, = call("geometry_topology", part_id=pid, kind="faces", surface="cylinder")["items"]
        call("feature_thread", part_id=pid, face_id=side["face_id"], size="M6")
        part, = call("geometry_measure", metrics=["valid"])["parts"]
        assert part["valid"] and 100 < part["volume_mm3"] < 220
    if hasattr(sketch_ops, "set_pattern_counts"):
        for kind, args in [("linear", dict(step_mm=[5, 0])), ("circular", dict(center_mm=[0, 0]))]:
            uid = new(kind)
            seed = call("sketch_add_circle", plane="Top", center_x_mm=10, center_y_mm=0, diameter_mm=2)
            result = call("sketch_"+kind+"_pattern", sketch_id=seed["feature_id"], count=4, **args)
            assert result["region_count"] == 4 and not result["failed_constraints"]
            resized = call("sketch_resize_pattern", sketch_id=seed["feature_id"],
                           pattern_id=result["patterns"][0]["pattern_id"], count=5)
            assert resized["region_count"] == 5
    if "frame" in F.RUNNERS:
        uid = new("Stand")
        assert "40x40x3" in call("frame_catalog")["shs"]
        path = call("sketch_add_rectangle", plane="Front", width_mm=400, height_mm=300)
        frame = call("frame_create", sketch_id=path["feature_id"], family="shs", size="40x40x3")
        assert len(frame["created_parts"]) == 4
        rows = call("frame_cut_list")["rows"]
        assert sorted(len(row["parts"]) for row in rows) == [2, 2]

        def members(points):
            path = call("sketch_path", plane="Top", points_mm=points)
            return call("frame_create", sketch_id=path["feature_id"], family="square", size="20",
                        corner="butt")["created_parts"]

        uid = new("Foot")
        bar, upright = members([[0, 0], [300, 0], [300, 200]])
        end = call("geometry_topology", part_id=bar, kind="faces", parallel=[1, 0, 0])["items"]
        face = min(end, key=lambda row: row["centroid_mm"][0])
        cap = call("frame_end_cap", part_id=bar, face_id=face["face_id"], thickness_mm=3)
        assert call("geometry_measure", part_ids=cap["created_parts"])["volume_mm3"] == pytest.approx(1200)
        edges = call("geometry_topology", part_id=upright, kind="edges", parallel=[0, 0, 1])["items"]
        corner = next(e for e in edges if e["centre_mm"] == pytest.approx([290, 10, 0]))
        brace = call("frame_gusset", part_id=upright, edge_id=corner["edge_id"], length_mm=40, thickness_mm=4)
        assert call("geometry_measure", part_ids=brace["created_parts"])["volume_mm3"] == pytest.approx(3200)

        uid = new("Cross")
        horizontal = members([[0, 0], [300, 0]])
        vertical = members([[150, -100], [150, 100]])
        call("frame_trim", keep_ids=horizontal, trim_ids=vertical)
        assert call("geometry_measure")["solid_count"] == 3
