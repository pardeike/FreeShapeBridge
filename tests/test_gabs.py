"""Exercise the production app and GABS MCP client in isolated directories."""

from contextlib import suppress
import json
from math import pi
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
from threading import Thread

import pytest

from freeshape_bridge.plugin import freeshape_gabs


@pytest.mark.skipif(not os.environ.get("FREESHAPE_TEST_GABS"), reason="requires a GABS binary")
@pytest.mark.parametrize("headless", [False, True], ids=["desktop", "headless"])
def test_gabs_launch_and_edit(tmp_path, monkeypatch, headless):
    root = Path(__file__).resolve().parents[1]
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    shutil.copy(freeshape_gabs.__file__, plugins)
    shutil.copy(root / "tests/fixtures/bridge_box.py", plugins)
    studio = tmp_path / "bracket.fshape"
    examples = root.parent / "FreeShape/examples"
    shutil.copy(examples / "bracket.fshape", studio)
    for filename in ("hinge.fasm", "hinge_parts.fshape"):
        shutil.copy(examples / filename, tmp_path)

    # QSettings uses native preferences on macOS unless its format is overridden.
    # Apply the test override before running FreeShape's normal entry point.
    settings = tmp_path / "freeshape.ini"
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "Path('freeshape-app.pid').write_text(str(os.getpid()))\n"
        "from PySide6 import QtCore\n"
        "from PySide6.QtCore import QSettings\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from freeshape.__main__ import main\n"
        "from freeshape.ui.mainwindow import MainWindow\n"
        "open_any = MainWindow.open_any\n"
        "def open_startup_document(window, path):\n"
        "    QApplication.processEvents()\n"
        "    assert getattr(window, '_freeshape_gabs_bridge', None) is None\n"
        "    return open_any(window, path)\n"
        "MainWindow.open_any = open_startup_document\n"
        "settings = sys.argv.pop(1)\n"
        "QtCore.QSettings = lambda *_: QSettings(settings, QSettings.Format.IniFormat)\n"
        "main()\n"
    )
    isolated = os.environ.get("FREESHAPE_TEST_ISOLATED") == "1"
    if isolated:
        (tmp_path / "freeshape.py").write_text("raise AssertionError('workspace import shadow')\n")
    launcher_args = [str(launcher), str(settings), str(studio)]
    if headless:
        launcher_args = ["-m", "freeshape_bridge.headless"]
    if isolated:
        launcher_args.insert(0, "-I")
    config = {
        "version": "1.0",
        "games": {"freeshape": {
            "id": "freeshape", "name": "FreeShape bridge test", "launchMode": "DirectPath",
            "target": sys.executable, "args": launcher_args,
            "workingDir": str(tmp_path),
            "env": {
                "FREESHAPE_PLUGINS": str(plugins),
                "FREESHAPE_BRIDGE_TIMINGS": str(tmp_path / "timings.jsonl"),
                "FREESHAPE_BRIDGE_DIRECTORY": str(tmp_path),
                "FREESHAPE_GABS_AUTOSTART": "1",
                "FREESHAPE_NO_RECOVERY": "1",
                "FREESHAPE_NO_SPLASH": "1",
                "FREESHAPE_AUTOSAVE_DIR": str(tmp_path / "autosave"),
                "QT_QPA_PLATFORM": "offscreen",
            },
            "unsetEnv": ["FREESHAPE_NO_PLUGINS"],
        }},
    }
    if headless:
        del config["games"]["freeshape"]["env"]["QT_QPA_PLATFORM"]
    config_dir = tmp_path / "gabs"
    config_dir.mkdir()
    (config_dir / "config.json").write_text(json.dumps(config))
    responses = Queue()
    serial = 0
    with (tmp_path / "gabs.log").open("w") as log, subprocess.Popen(
        [os.environ["FREESHAPE_TEST_GABS"], "server", "--configDir", str(config_dir),
         "--log-level", "error"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8",
    ) as gabs:
        def read():
            for line in gabs.stdout:
                responses.put(json.loads(line))
            responses.put(None)

        Thread(target=read, daemon=True).start()

        def send(method, params, request_id=None):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if request_id is not None:
                message["id"] = request_id
            gabs.stdin.write(json.dumps(message) + "\n")
            gabs.stdin.flush()

        def rpc(method, params):
            nonlocal serial
            serial += 1
            send(method, params, serial)
            while True:
                response = responses.get(timeout=30)
                assert response is not None, (tmp_path / "gabs.log").read_text(encoding="utf-8")
                if response.get("id") == serial:
                    assert "error" not in response, response
                    return response["result"]

        def tool(name, /, **kwargs):
            result = rpc("tools/call", {"name": name, "arguments": kwargs})
            assert not result.get("isError"), result
            return result.get("structuredContent") or json.loads(result["content"][0]["text"])

        try:
            rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                               "clientInfo": {"name": "FreeShapeBridge test", "version": "1"}})
            send("notifications/initialized", {})
            start = tool("games_start", gameId="freeshape", timeout=15)
            runtime = config_dir / "freeshape" / "runtime.json"
            if not headless and os.name == "nt" and runtime.is_file():
                tracked = json.loads(runtime.read_text(encoding="utf-8"))["gamePid"]
                application = int((tmp_path / "freeshape-app.pid").read_text(encoding="utf-8"))
                print(f"Windows process evidence: GABS tracked PID {tracked}, FreeShape PID {application}")
            names = tool("games_tool_names", gameId="freeshape")
            assert "freeshape_document_inspect" in json.dumps(names), (start, names)
            from freeshape import plugins as host_plugins
            if headless:
                status = tool("freeshape_session_status")
                assert not status["desktop_loaded"] and not status["widgets_loaded"]
                assert not settings.exists()
                tool("freeshape_document_open_studio", filename=studio.name)
                initial, = [d for d in tool("freeshape_document_list")["documents"] if d["active"]]
            elif getattr(host_plugins, "API_VERSION", 1) >= 2:
                [initial] = tool("freeshape_document_list")["documents"]
                assert initial["active"] and initial["kind"] == "studio"
            view = tool("freeshape_document_inspect")
            assert view["parts"] and not view["errors"]
            schema = tool("games_tool_detail", tool="freeshape_geometry_measure")
            assert "part_ids" in json.dumps(schema) and "area_mm2" in json.dumps(schema)
            measured = tool("freeshape_geometry_measure", document_id=view["document_id"],
                            metrics=["area_mm2", "valid"])
            assert measured["revision"] == view["revision"]
            assert measured["parts"][0]["volume_mm3"] == pytest.approx(view["parts"][0]["volume_mm3"])
            checked_args = dict(document_id=view["document_id"], if_revision=view["revision"],
                                operation="feature/set_extrusion_depth", args=dict(feature_id="F2", depth_mm=36),
                                expect={"volume_mm3": -1}, delta=True, compact=True)
            failed = rpc("tools/call", {"name": "freeshape_document_apply", "arguments": checked_args})
            assert failed["isError"]
            message = failed["content"][0]["text"]
            assert "EXPECTATION_FAILED" in message, message
            detail, _ = json.JSONDecoder().raw_decode(message.split(" | ", 1)[1])
            assert detail["mutation"] == "rejected" and detail["revision"] == view["revision"]
            assert detail["actual"] > 0
            checked_args["expect"] = {"volume_mm3": detail["actual"]}
            checked_args["operation_id"] = "recover-depth"
            committed = tool("freeshape_document_apply", **checked_args)
            receipt = tool("freeshape_document_outcome", operation_id="recover-depth")
            assert receipt["result"] == committed
            assert tool("freeshape_document_apply", **checked_args) == committed
            assert committed["mutation"] == "committed" and "measurements" not in committed
            assert committed["delta"]["changed"]
            tool("freeshape_document_undo", document_id=view["document_id"])
            updated = tool("freeshape_feature_set_extrusion_depth", document_id=view["document_id"],
                           feature_id="F2", depth_mm=36)
            assert not updated["errors"]
            assert next(f for f in updated["features"] if f["id"] == "F2")["depth_mm"] == 36
            document_id = view["document_id"]
            rectangle = tool("freeshape_sketch_add_rectangle", document_id=document_id,
                             plane="Top", width_mm=20, height_mm=10)
            assert rectangle["degrees_of_freedom"] == 0
            assert rectangle["regions"][0]["area_mm2"] == pytest.approx(200)
            variable = tool("freeshape_feature_add_variable", document_id=document_id,
                 name="bridge_depth", expression="8 mm")
            extrusion = tool("freeshape_feature_add_extrusion", document_id=document_id,
                             sketch_id=rectangle["feature_id"], depth="#bridge_depth")
            assert not extrusion["errors"]
            new_part = next(part for part in extrusion["parts"]
                            if part["id"] not in {part["id"] for part in updated["parts"]})
            assert new_part["volume_mm3"] == pytest.approx(1600)
            topology = tool("freeshape_geometry_topology", document_id=document_id,
                            part_id=new_part["id"], kind="faces", surface="plane", parallel=[0, 0, 1])
            assert topology["total"] == 2 and not topology["truncated"]
            diagnosis = tool("freeshape_sketch_inspect", document_id=document_id, sketch_id=rectangle["feature_id"])
            assert diagnosis["degrees_of_freedom"] == 0 and diagnosis["region_count"] == 1
            sweep = tool("freeshape_configuration_probe", document_id=document_id,
                         if_revision=extrusion["revision"], cases=[
                             dict(name=str(depth), overrides={variable["feature_id"]: str(depth)},
                                  expect={"parts": [{"part_id": new_part["id"], "volume_mm3": depth*200}]})
                             for depth in (8, 10, 12)])
            assert sweep["all_passed"], sweep
            assert tool("freeshape_document_inspect") == {k: v for k, v in extrusion.items()
                                                         if k != "feature_id"}
            resized = tool("freeshape_feature_set_variable", document_id=document_id,
                           feature_id=variable["feature_id"], expression="16 mm")
            assert not resized["errors"]
            assert next(part for part in resized["parts"] if part["id"] == new_part["id"])[
                "volume_mm3"] == pytest.approx(3200)
            reverted = tool("freeshape_document_undo", document_id=document_id)
            assert next(part for part in reverted["parts"] if part["id"] == new_part["id"])[
                "volume_mm3"] == pytest.approx(1600)
            backing = tool("freeshape_document_backing_file", document_id=document_id)
            original = studio.read_bytes()
            studio.write_bytes(original + b"\n")
            rejected = rpc("tools/call", {
                "name": "freeshape_document_save", "arguments": {"document_id": document_id, **backing},
            })
            assert rejected["isError"], rejected
            assert studio.read_bytes() == original + b"\n"
            current = tool("freeshape_document_backing_file", document_id=document_id)
            saved = tool("freeshape_document_save", document_id=document_id, **current)
            assert not saved["dirty"]
            from freeshape.document import Document
            from freeshape import kernel as K

            reloaded = Document.load(str(studio))
            assert not reloaded.errors
            assert reloaded.uid == document_id
            assert reloaded.feature(extrusion["feature_id"])["params"]["depth"] == "#bridge_depth"
            assert K.volume(reloaded.state.parts[new_part["id"]].shape) == pytest.approx(1600)
            assert not (tmp_path / "bracket.fshape.tmp").exists()
            assert reloaded.versions
            tool("freeshape_exchange_export_part", document_id=document_id,
                 part_id=new_part["id"], filename="solid.step")
            imported = K.import_step(str(tmp_path / "solid.step"))
            assert len(imported) == 1
            assert K.volume(imported[0]) == pytest.approx(1600, abs=1e-5)
            for actual, expected in zip(K.bbox(imported[0]),
                                        K.bbox(reloaded.state.parts[new_part["id"]].shape)):
                assert actual == pytest.approx(expected, abs=1e-6)
            tool("freeshape_exchange_export_part", document_id=document_id,
                 part_id=new_part["id"], filename="solid.stl")
            mesh = (tmp_path / "solid.stl").read_bytes()
            triangles = int.from_bytes(mesh[80:84], "little")
            assert triangles == 12 and len(mesh) == 84 + 50 * triangles
            _verify_mesh(mesh, 1600)
            for filename in ("solid.stl", "../outside.stl"):
                rejected = rpc("tools/call", {
                    "name": "freeshape_exchange_export_part",
                    "arguments": {"document_id": document_id, "part_id": new_part["id"],
                                  "filename": filename},
                })
                assert rejected["isError"], rejected
            assert (tmp_path / "solid.stl").read_bytes() == mesh
            assert not (tmp_path.parent / "outside.stl").exists()
            roundtrip = tool("freeshape_exchange_import_step", document_id=document_id,
                             filename="solid.step")
            assert not roundtrip["errors"]
            inserted = [part for part in roundtrip["parts"] if part["id"] not in
                        {existing["id"] for existing in reverted["parts"]}]
            assert [part["volume_mm3"] for part in inserted] == pytest.approx([1600])
            undo_import = tool("freeshape_document_undo", document_id=document_id)
            assert undo_import["parts"] == reverted["parts"]
            undone = tool("freeshape_document_undo", document_id=document_id)
            assert {part["id"] for part in undone["parts"]} == {part["id"] for part in updated["parts"]}
            created = tool("freeshape_feature_add_extrusion", document_id=document_id,
                           sketch_id=rectangle["feature_id"], depth="#bridge_depth")
            solid = next(part for part in created["parts"] if part["id"] not in
                         {existing["id"] for existing in undone["parts"]})
            sheet_sketch = tool("freeshape_sketch_add_rectangle", document_id=document_id,
                                plane="Top", width_mm=80, height_mm=50)
            sheet = tool("freeshape_sheet_add_base", document_id=document_id,
                         sketch_id=sheet_sketch["feature_id"], thickness_mm=1.5, radius_mm=1.5, k_factor=0.44)
            sheet_id = sheet["part_id"]
            cut_edges = tool("freeshape_sheet_list_edges", document_id=document_id, part_id=sheet_id)
            edge = next(edge for edge in cut_edges["edges"]
                        if all(point[1:] == pytest.approx([0, 1.5]) for point in edge["endpoints_mm"]))
            bent = tool("freeshape_sheet_add_flange", document_id=document_id, part_id=sheet_id,
                        edge_id=edge["edge_id"], length_mm=20, angle_degrees=90)
            assert bent["bend_count"] == 1
            assert bent["bounds_mm"][1][2] == pytest.approx(20, abs=1e-6)
            flat = tool("freeshape_sheet_export_flat", document_id=document_id, part_id=sheet_id,
                        filename="flat.dxf")
            assert flat["bend_count"] == 1 and flat["face_count"] == 1
            allowance = pi / 2 * (1.5 + 0.44 * 1.5)
            flat_width = 50 + allowance + (20 - 1.5 - 1.5)
            assert flat["flat_area_mm2"] == pytest.approx(80 * flat_width)
            import ezdxf

            flat_file = ezdxf.readfile(tmp_path / "flat.dxf")
            assert flat_file.units == ezdxf.units.MM
            flat_entities = flat_file.modelspace()
            [bend] = flat_entities.query('LINE[layer=="BEND"]')
            assert (bend.dxf.end - bend.dxf.start).magnitude == pytest.approx(80, abs=1e-6)
            cut = flat_entities.query('LINE[layer=="CUT"]')
            assert len(cut) >= 4
            points = [point for line in cut for point in (line.dxf.start, line.dxf.end)]
            assert max(p.x for p in points) - min(p.x for p in points) == pytest.approx(80)
            assert max(p.y for p in points) - min(p.y for p in points) == pytest.approx(flat_width)
            assert bend.dxf.start.y == pytest.approx(-allowance / 2)
            assert bend.dxf.end.y == pytest.approx(-allowance / 2)
            assert any("UP 90° R1.5" in note.dxf.text for note in flat_entities.query('TEXT[layer=="NOTES"]'))
            layout = tool("freeshape_sheet_nest", document_id=document_id, part_id=sheet_id,
                          quantity=2, width_mm=200, height_mm=100, spacing_mm=5, margin_mm=5,
                          filename="layout.dxf")
            assert layout["sheet_count"] == 1 and layout["placement_count"] == 2
            nest_entities = ezdxf.readfile(tmp_path / "layout.dxf").modelspace()
            assert len(nest_entities.query('LINE[layer=="BEND"]')) == 2
            placed_cut = nest_entities.query('LINE[layer=="CUT"]')
            assert all(5 - 1e-6 <= point.x <= 195 + 1e-6 and 5 - 1e-6 <= point.y <= 95 + 1e-6
                       for line in placed_cut for point in (line.dxf.start, line.dxf.end))
            assert len(nest_entities.query('LWPOLYLINE[layer=="SHEET"]')) == 1
            x0, x1, x2, x3 = sorted({round(point.x, 6) for line in placed_cut
                                     for point in (line.dxf.start, line.dxf.end)})
            assert x2 - x1 >= 5 - 1e-6
            assert x1 - x0 == pytest.approx(x3 - x2)
            rejected = rpc("tools/call", {
                "name": "freeshape_sheet_nest",
                "arguments": {"document_id": document_id, "part_id": sheet_id, "quantity": 2,
                              "width_mm": 30, "height_mm": 30, "spacing_mm": 5,
                              "margin_mm": 5, "filename": "too-small.dxf"},
            })
            assert rejected["isError"], rejected
            assert not (tmp_path / "too-small.dxf").exists()
            studio_file = tool("freeshape_document_backing_file", document_id=document_id)
            tool("freeshape_document_save", document_id=document_id, **studio_file)
            drawing = tool("freeshape_drawing_create", filename="bracket.fshape", part_id=solid["id"])
            drawing_id = drawing["document_id"]
            view = tool("freeshape_drawing_add_base_view", document_id=drawing_id, orientation="Top",
                        paper_x_mm=100, paper_y_mm=100, revision=drawing["revision"])
            dimension = tool("freeshape_drawing_dimension_span", document_id=drawing_id,
                             view_id=view["view_id"], axis="horizontal", revision=view["revision"])
            assert dimension["measurement_mm"] == pytest.approx(20)
            tool("freeshape_drawing_export_dxf", document_id=drawing_id, filename="solid.dxf",
                 revision=dimension["revision"])
            import ezdxf

            entities = ezdxf.readfile(tmp_path / "solid.dxf").modelspace()
            [dim] = entities.query("DIMENSION")
            assert dim.get_measurement() * dim.override().get("dimlfac", 1) == pytest.approx(20)
            assert dim.dxf.layer == "DIM"
            lines = entities.query('LINE[layer=="VISIBLE"]')
            assert len(lines) == 4
            lengths = sorted((line.dxf.end - line.dxf.start).magnitude for line in lines)
            assert lengths == pytest.approx([10, 10, 20, 20])
            assert not entities.query('LWPOLYLINE[layer=="VISIBLE"]')
            exported = (tmp_path / "solid.dxf").read_bytes()
            for filename, revision in (("solid.dxf", dimension["revision"]), ("stale.dxf", view["revision"])):
                rejected = rpc("tools/call", {
                    "name": "freeshape_drawing_export_dxf",
                    "arguments": {"document_id": drawing_id, "filename": filename, "revision": revision},
                })
                assert rejected["isError"], rejected
            assert (tmp_path / "solid.dxf").read_bytes() == exported
            assert not (tmp_path / "stale.dxf").exists()
            script_path = tmp_path / "project.py"
            export = tool("freeshape_document_export_script", document_id=drawing_id,
                          filename=script_path.name)
            assert set(export["document_kinds"]) == {"studio", "drawing"}
            from freeshape import script as FScript

            standalone = tmp_path / "standalone"
            standalone.mkdir()
            portable_script = standalone / "project.py"
            shutil.copy(script_path, portable_script)
            assert str(studio) not in portable_script.read_text(encoding="utf-8")
            rebuilt_project = FScript.run_file(str(portable_script))
            assert not rebuilt_project.errors()
            rebuilt_docs = {doc.kind: doc for doc in rebuilt_project.documents()}
            assert set(rebuilt_docs) == {"studio", "drawing"}
            rebuilt_drawing = rebuilt_docs["drawing"]
            assert not rebuilt_drawing.error
            assert K.volume(rebuilt_docs["studio"].state.parts[solid["id"]].shape) == pytest.approx(1600)
            assert rebuilt_drawing.dim_geometry(rebuilt_drawing.annots[0])[2] == pytest.approx(20)
            original_script = script_path.read_bytes()
            rejected = rpc("tools/call", {
                "name": "freeshape_document_export_script",
                "arguments": {"document_id": drawing_id, "filename": script_path.name},
            })
            assert rejected["isError"] and script_path.read_bytes() == original_script
            occupied_drawing = tmp_path / "occupied.fdwg"
            occupied_drawing.write_bytes(b"keep this")
            rejected = rpc("tools/call", {
                "name": "freeshape_drawing_save_new",
                "arguments": {"document_id": drawing_id, "filename": occupied_drawing.name,
                              "revision": dimension["revision"]},
            })
            assert rejected["isError"] and occupied_drawing.read_bytes() == b"keep this"
            after_rejection = tool("freeshape_drawing_inspect")
            assert after_rejection["dirty"] and after_rejection["filename"] is None
            saved_drawing = tool("freeshape_drawing_save_new", document_id=drawing_id,
                                 filename="solid.fdwg", revision=dimension["revision"])
            assert not saved_drawing["dirty"]
            persisted_drawing = json.loads((tmp_path / "solid.fdwg").read_text(encoding="utf-8"))
            assert persisted_drawing["source"]["relpath"] == "bracket.fshape"
            from freeshape.drawing import DrawingDoc

            saved_studio = Document.load(str(studio))
            reopened_from_disk = DrawingDoc.load(
                str(tmp_path / "solid.fdwg"), resolver=lambda source: saved_studio.state.parts[source["part"]].shape,
            )
            assert reopened_from_disk.error is None
            [annotation] = reopened_from_disk.annots
            assert annotation["id"] == dimension["dimension_id"]
            assert not annotation["a"].get("lost") and not annotation["b"].get("lost")
            assert reopened_from_disk.dim_geometry(annotation)[2] == pytest.approx(20)
            shutil.copy(tmp_path / "solid.fdwg", tmp_path / "reopen.fdwg")
            reopened_drawing = tool("freeshape_drawing_open", filename="reopen.fdwg")
            assert reopened_drawing["error"] is None
            assert reopened_drawing["views"] == dimension["views"]
            assert reopened_drawing["dimensions"] == dimension["dimensions"]
            assert reopened_drawing["revision"] != saved_drawing["revision"]
            assembly = tool("freeshape_assembly_open", filename="hinge.fasm")
            assert not assembly["errors"]
            assert len(assembly["instances"]) == 3 and len(assembly["mates"]) == 2
            base = next(instance for instance in assembly["instances"] if instance["fixed"])
            asm_id = assembly["document_id"]
            pairs = tool("freeshape_assembly_clearance", document_id=asm_id, revision=assembly["revision"],
                         instance_ids=[base["id"]], against_rest=True, clearance_mm=.2)
            assert len(pairs["pairs"]) == 2 and not pairs["truncated"]
            assert all(p["classification"] != "indeterminate" for p in pairs["pairs"]), pairs
            assert tool("freeshape_assembly_inspect") == assembly
            assembly_file = json.loads((tmp_path / "hinge.fasm").read_text(encoding="utf-8"))
            assembly_file["instances"][0]["source"].update(path="../outside.fshape", relpath="../outside.fshape")
            (tmp_path / "outside.fasm").write_text(json.dumps(assembly_file))
            rejected = rpc("tools/call", {
                "name": "freeshape_assembly_open", "arguments": {"filename": "outside.fasm"},
            })
            assert rejected["isError"], rejected
            insertion = tool("freeshape_assembly_insert_part", document_id=asm_id,
                             filename="hinge_parts.fshape", part_id=base["part_id"], revision=assembly["revision"])
            inserted_id = insertion["instance_id"]
            placed = next(instance for instance in insertion["instances"] if instance["id"] == inserted_id)
            assert placed["transform"] != base["transform"]
            assert sum(row["qty"] for row in insertion["bom"]) == 4
            assert any(row["qty"] == 2 and placed["name"] in row["instances"] for row in insertion["bom"])
            rejected = rpc("tools/call", {
                "name": "freeshape_assembly_fasten_origins",
                "arguments": {"document_id": asm_id, "base_id": base["id"],
                              "moving_id": inserted_id, "revision": assembly["revision"]},
            })
            assert rejected["isError"], rejected
            assert tool("freeshape_assembly_inspect") == {key: value for key, value in insertion.items()
                                                         if key != "instance_id"}
            mated = tool("freeshape_assembly_fasten_origins", document_id=asm_id,
                         base_id=base["id"], moving_id=inserted_id, revision=insertion["revision"])
            assert not mated["errors"]
            assert mated["degrees_of_freedom"] == insertion["degrees_of_freedom"] - 6
            mated_part = next(instance for instance in mated["instances"] if instance["id"] == inserted_id)
            assert mated_part["degrees_of_freedom"] == 0
            for actual, expected in zip(mated_part["transform"], base["transform"]):
                assert actual == pytest.approx(expected, abs=1e-6)
            undone_mate = tool("freeshape_assembly_undo", document_id=asm_id, revision=mated["revision"])
            assert len(undone_mate["mates"]) == 2
            assert next(instance for instance in undone_mate["instances"]
                        if instance["id"] == inserted_id)["transform"] == placed["transform"]
            hinge = next(mate for mate in undone_mate["mates"] if mate["type"] == "revolute")
            driven = tool("freeshape_assembly_turn_revolute", document_id=asm_id,
                          mate_id=hinge["id"], degrees=30, revision=undone_mate["revision"])
            assert not driven["errors"]
            import numpy as np

            before = {instance["id"]: instance for instance in undone_mate["instances"]}
            after = {instance["id"]: instance for instance in driven["instances"]}
            for instance_id, instance in before.items():
                if instance["fixed"]:
                    assert after[instance_id]["transform"] == instance["transform"]
            previous_pose = np.array(before[hinge["moving_id"]]["transform"])[:3, :3]
            driven_pose = np.array(after[hinge["moving_id"]]["transform"])[:3, :3]
            assert np.trace(driven_pose @ previous_pose.T) == pytest.approx(1 + 2 * np.cos(np.pi / 6))
            reset = tool("freeshape_assembly_undo", document_id=asm_id, revision=driven["revision"])
            assert reset["instances"] == undone_mate["instances"]
            final_mate = tool("freeshape_assembly_fasten_origins", document_id=asm_id,
                              base_id=base["id"], moving_id=inserted_id, revision=reset["revision"])
            assert not final_mate["errors"]
            backing = tool("freeshape_assembly_backing_file", document_id=asm_id)
            saved_assembly = tool("freeshape_assembly_save", document_id=asm_id,
                                  revision=final_mate["revision"], **backing)
            assert not saved_assembly["dirty"]
            from freeshape.assembly import AssemblyDoc

            persisted_assembly = json.loads((tmp_path / "hinge.fasm").read_text(encoding="utf-8"))
            assert len(persisted_assembly["instances"]) == 4
            for instance in persisted_assembly["instances"]:
                assert instance["source"]["relpath"] == "hinge_parts.fshape"
            linked_studio = Document.load(str(tmp_path / "hinge_parts.fshape"))
            reloaded_assembly = AssemblyDoc.load(
                str(tmp_path / "hinge.fasm"),
                resolver=lambda source: linked_studio.state.parts[linked_studio.part_id(source["part"])],
            )
            assert not reloaded_assembly.errors and reloaded_assembly.bom() == saved_assembly["bom"]
            assert reloaded_assembly.mate(final_mate["mate_id"])["b"]["inst"] == inserted_id
            assert {instance["id"]: instance["T"] for instance in reloaded_assembly.instances} == {
                instance["id"]: instance["transform"] for instance in saved_assembly["instances"]
            }
            assert reloaded_assembly.dof == saved_assembly["degrees_of_freedom"]
            source_studio = tool("freeshape_document_open_studio", filename="hinge_parts.fshape")
            assert source_studio["name"] == "hinge_parts"
            live_assembly = tool("freeshape_assembly_open", filename="hinge.fasm")
            assembly_script = tool("freeshape_document_export_script", document_id=asm_id,
                                   filename="hinge_project.py")
            assert set(assembly_script["document_kinds"]) == {"studio", "assembly"}
            portable_assembly = standalone / "hinge_project.py"
            shutil.copy(tmp_path / "hinge_project.py", portable_assembly)
            assert str(tmp_path / "hinge_parts.fshape") not in portable_assembly.read_text(encoding="utf-8")
            built_assembly = FScript.run_file(str(portable_assembly))
            assert not built_assembly.errors()
            rebuilt_assembly = next(doc for doc in built_assembly.documents() if doc.kind == "assembly")
            assert rebuilt_assembly.bom() == live_assembly["bom"]
            assert rebuilt_assembly.dof == saved_assembly["degrees_of_freedom"]
            source = tool("freeshape_document_open_studio", filename="bracket.fshape")
            assert source["document_id"] == document_id
            rows = [{"name": "Short", "vars": {"bridge_depth": "8 mm"}},
                    {"name": "Long", "vars": {"bridge_depth": "16 mm"}, "suppress": [bent["feature_id"]]}]
            configured = tool("freeshape_configuration_set_table", document_id=document_id,
                              rows=rows, active="Short")
            assert configured["configuration"] == "Short"
            assert next(part["volume_mm3"] for part in configured["parts"] if part["id"] == solid["id"]) == pytest.approx(1600)
            invalid = rpc("tools/call", {
                "name": "freeshape_configuration_set_table",
                "arguments": {"document_id": document_id, "active": "Broken",
                              "rows": [{"name": "Broken", "vars": {"bridge_depth": "0 mm"}}]},
            })
            assert invalid["isError"]
            assert tool("freeshape_document_inspect")["configuration"] == "Short"

            Document().save(str(tmp_path / "derived.fshape"))
            derived = tool("freeshape_document_open_studio", filename="derived.fshape")
            linked = tool("freeshape_feature_derive_part", document_id=derived["document_id"],
                          filename="bracket.fshape", part_id=solid["id"], configuration="Long")
            assert [part["volume_mm3"] for part in linked["parts"]] == pytest.approx([3200])
            linked_config = tool("freeshape_configuration_set_table", document_id=derived["document_id"],
                                 rows=[{"name": "Linked"}], active="Linked")
            tool("freeshape_document_open_studio", filename="bracket.fshape")
            cycle = rpc("tools/call", {
                "name": "freeshape_feature_derive_part",
                "arguments": {"document_id": document_id, "filename": "derived.fshape",
                              "part_id": linked_config["parts"][0]["id"], "configuration": "Linked"},
            })
            assert cycle["isError"]
            protected = rpc("tools/call", {
                "name": "freeshape_configuration_set_table",
                "arguments": {"document_id": document_id, "active": "Short", "rows": rows[:1]},
            })
            assert protected["isError"]
            active = tool("freeshape_configuration_activate", document_id=document_id, name="Long")
            assert next(part["volume_mm3"] for part in active["parts"] if part["id"] == solid["id"]) == pytest.approx(3200)
            assert next(part["volume_mm3"] for part in active["parts"] if part["id"] == sheet_id) == pytest.approx(80 * 50 * 1.5)
            undone_switch = tool("freeshape_document_undo", document_id=document_id)
            assert undone_switch["configuration"] == "Short"
            assert undone_switch["configurations"] == ["Short", "Long"]
            rows[1]["vars"]["bridge_depth"] = "12 mm"
            tool("freeshape_configuration_set_table", document_id=document_id, rows=rows, active="Short")
            source_file = tool("freeshape_document_backing_file", document_id=document_id)
            tool("freeshape_document_save", document_id=document_id, **source_file)
            updated_link = tool("freeshape_document_open_studio", filename="derived.fshape")
            assert [part["volume_mm3"] for part in updated_link["parts"]] == pytest.approx([2400])
            derived_file = tool("freeshape_document_backing_file", document_id=derived["document_id"])
            tool("freeshape_document_save", document_id=derived["document_id"], **derived_file)
            reopened_source = Document.load(str(studio))
            assert reopened_source.config_names() == ["Short", "Long"]
            assert reopened_source.active_config() == "Short"
            document_copy = Document.load(str(tmp_path / "derived.fshape"))
            assert not document_copy.errors
            assert [K.volume(part.shape) for part in document_copy.state.parts.values()] == pytest.approx([2400])
            from freeshape import features as F

            link_calls = []

            def resolve_persisted_source(params):
                link_calls.append((params["uid"], params["config"], params["path"]))
                part = reopened_source.state_for(params["config"]).parts[params["parts"][0]]
                return [(part.name, part.shape, part.color, part.face_colors)]

            with monkeypatch.context() as context:
                context.setattr(F, "LINKER", resolve_persisted_source)
                live = Document.load(str(tmp_path / "derived.fshape"))
            assert link_calls and all(call == (document_id, "Long", str(studio)) for call in link_calls)
            assert not live.errors
            assert [K.volume(part.shape) for part in live.state.parts.values()] == pytest.approx([2400])
            if headless:
                _verify_batch(tool, rpc, tmp_path)
                current = tool("freeshape_document_inspect")
                rejected = rpc("tools/call", {"name": "freeshape_document_present",
                               "arguments": {"document_id": current["document_id"]}})
                assert rejected["isError"] and "Save the document" in str(rejected)
                images = set()
                for direction in ("front", "right", "top", "isometric"):
                    png = tool("freeshape_geometry_preview", document_id=current["document_id"],
                               part_ids=[current["parts"][0]["id"]], view=direction, filename=direction+".png")
                    images.add((tmp_path / png["filename"]).read_bytes())
                assert len(images) == 4
                _verify_enclosure(tool, tmp_path)
                _verify_phone_stand(tool, rpc, tmp_path)
                _verify_restart(tool, tmp_path)
                from profile_designs import verify_designs
                verify_designs(tool, tmp_path, _verify_mesh)
                from manufacturing_workflow import verify_manufacturing
                verify_manufacturing(tool, tmp_path)
                status = tool("freeshape_session_status")
                assert not status["desktop_loaded"] and not status["widgets_loaded"]
                assert not settings.exists()
                return
            if getattr(host_plugins, "API_VERSION", 1) >= 2:
                _verify_batch(tool, rpc, tmp_path)
                new_studio = tool("freeshape_document_new", kind="studio", name="New test studio")
                assert new_studio["active"] and new_studio["name"] == "New test studio"
                assert tool("freeshape_document_inspect")["document_id"] == new_studio["document_id"]

                # Open replaces an untouched Part Studio. Its session handle must expire.
                Document().save(str(tmp_path / "replacement.fshape"))
                tool("freeshape_document_open_studio", filename="replacement.fshape")
                expired = rpc("tools/call", {"name": "freeshape_document_activate",
                              "arguments": {"handle": new_studio["handle"]}})
                assert expired["isError"]

                studio_to_save = tool("freeshape_document_new", kind="studio", name="Save test studio")
                doc_id = studio_to_save["document_id"]
                collision = rpc("tools/call", {"name": "freeshape_document_save_new",
                                "arguments": {"document_id": doc_id, "filename": studio.name}})
                assert collision["isError"]
                saved = tool("freeshape_document_save_new", document_id=doc_id, filename="new.fshape")
                assert tool("freeshape_document_backing_file", document_id=doc_id) == saved
                assert Document.load(str(tmp_path / saved["filename"])).uid == doc_id

                assembly = tool("freeshape_document_new", kind="assembly", name="New test assembly")
                assert assembly["active"] and assembly["kind"] == "assembly"
                info = tool("freeshape_assembly_inspect")
                assert info["document_id"] == assembly["document_id"]
                inserted = tool("freeshape_assembly_insert_part", document_id=assembly["document_id"],
                                revision=info["revision"], filename=studio.name, part_id=solid["id"])
                saved = tool("freeshape_assembly_save_new", document_id=assembly["document_id"],
                             filename="new.fasm", revision=inserted["revision"])
                persisted = json.loads((tmp_path / saved["filename"]).read_text(encoding="utf-8"))
                assert persisted["uid"] == assembly["document_id"]
                assert persisted["instances"][0]["source"]["relpath"] == studio.name
                result = tool("freeshape_document_activate", handle=initial["handle"])
                assert result["active"] and result["document_id"] == document_id
                duplicates = tmp_path / "duplicate.fshape"
                shutil.copyfile(studio, duplicates)
                duplicate = rpc("tools/call", {"name": "freeshape_document_open_studio",
                                "arguments": {"filename": duplicates.name}})
                assert duplicate["isError"]
                listed = tool("freeshape_document_list")["documents"]
                assert [entry for entry in listed if entry["active"]] == [result]

            before_plugin = tool("freeshape_document_open_studio", filename="bracket.fshape")
            catalog = tool("freeshape_plugin_list_features")
            [spec] = catalog["features"]
            assert spec["feature_type"] == "plugin:bridge-test-box"
            assert {field["key"] for field in spec["fields"]} == {"width", "height", "style"}
            rejected = rpc("tools/call", {
                "name": "freeshape_plugin_add_feature",
                "arguments": {"document_id": document_id, "feature_type": spec["feature_type"],
                              "parameters": {"width": 0}},
            })
            assert rejected["isError"]
            assert tool("freeshape_document_inspect") == before_plugin
            built = tool("freeshape_plugin_add_feature", document_id=document_id,
                         feature_type=spec["feature_type"],
                         parameters={"height": "#bridge_depth", "style": "double"})
            previous_ids = {part["id"] for part in before_plugin["parts"]}
            [plugin_part] = [part for part in built["parts"] if part["id"] not in previous_ids]
            assert not built["errors"] and plugin_part["volume_mm3"] == pytest.approx(3200)
            rebuilt = tool("freeshape_configuration_activate", document_id=document_id, name="Long")
            assert next(part["volume_mm3"] for part in rebuilt["parts"] if part["id"] == plugin_part["id"]) == pytest.approx(4800)
            plugin_file = tool("freeshape_document_backing_file", document_id=document_id)
            tool("freeshape_document_save", document_id=document_id, **plugin_file)
            persisted_plugin = json.loads(studio.read_text(encoding="utf-8"))["plugin_copies"][built["feature_id"]]
            assert persisted_plugin["breps"]
            from freeshape import plugins as P

            assert "plugin:bridge-test-box" not in P.FEATURES
            fallback = Document.load(str(studio))
            assert not fallback.errors
            assert fallback.feature(built["feature_id"])["type"] == "plugin:bridge-test-box"
            assert K.volume(fallback.state.parts[plugin_part["id"]].shape) == pytest.approx(4800)
            selection = tool("freeshape_geometry_list_edges", document_id=document_id, part_id=plugin_part["id"])
            edge = next(edge for edge in selection["edges"]
                        if edge.get("length_mm") == pytest.approx(24)
                        and all(point[:2] == pytest.approx([0, 0]) for point in edge["endpoints_mm"]))
            assert edge["convex"] is True
            failure_inputs = ((solid["id"], 2), (plugin_part["id"], 100))
            for part_id, radius in failure_inputs:
                rejected = rpc("tools/call", {
                    "name": "freeshape_feature_add_fillet",
                    "arguments": {"document_id": document_id, "part_id": part_id,
                                  "edge_ids": [edge["edge_id"]], "radius_mm": radius},
                })
                assert rejected["isError"]
            assert tool("freeshape_document_inspect")["parts"] == rebuilt["parts"]
            rounded = tool("freeshape_feature_add_fillet", document_id=document_id,
                           part_id=plugin_part["id"], edge_ids=[edge["edge_id"]], radius_mm=2)
            assert not rounded["errors"]
            [part] = [part for part in rounded["parts"] if part["id"] == plugin_part["id"]]
            assert part["volume_mm3"] == pytest.approx(4800 - 24 * (4 - pi))
            stale = rpc("tools/call", {
                "name": "freeshape_feature_add_fillet",
                "arguments": {"document_id": document_id, "part_id": plugin_part["id"],
                              "edge_ids": [edge["edge_id"]], "radius_mm": 2},
            })
            assert stale["isError"]
            restored = tool("freeshape_document_undo", document_id=document_id)
            assert next(part for part in restored["parts"] if part["id"] == plugin_part["id"])[
                "volume_mm3"] == pytest.approx(4800)
            selection = tool("freeshape_geometry_list_edges", document_id=document_id, part_id=plugin_part["id"])
            edge = next(edge for edge in selection["edges"]
                        if edge.get("length_mm") == pytest.approx(24)
                        and all(point[:2] == pytest.approx([0, 0]) for point in edge["endpoints_mm"]))
            bevel = tool("freeshape_feature_add_chamfer", document_id=document_id,
                         part_id=plugin_part["id"], edge_ids=[edge["edge_id"]], distance_mm=2)
            assert not bevel["errors"]
            assert next(part for part in bevel["parts"] if part["id"] == plugin_part["id"])[
                "volume_mm3"] == pytest.approx(4752)
            _verify_phone_stand(tool, rpc, tmp_path)
            _verify_script_saved_links(tool, rpc, tmp_path, portable_assembly, portable_script)
            if getattr(host_plugins, "API_VERSION", 1) >= 2:
                _verify_enclosure(tool, tmp_path)
            assert settings.is_file(), "FreeShape settings escaped isolation"
        finally:
            if gabs.poll() is None:
                try:
                    with suppress(OSError):
                        rpc("tools/call", {"name": "games_kill", "arguments": {"gameId": "freeshape"}})
                finally:
                    gabs.terminate()
            with suppress(OSError):
                gabs.stdin.close()


def _verify_phone_stand(tool, rpc, tmp_path):
    from math import atan2, cos, degrees, radians, sin
    from freeshape.document import Document

    path = tmp_path / "phone-stand.fshape"
    Document().save(str(path))
    opened = tool("freeshape_document_open_studio", filename=path.name)
    doc_id = opened["document_id"]
    a = radians(65)
    dx, dy = 65 * cos(a), 65 * sin(a)
    points = [[0, 0], [80, 0], [80, 5], [46, 5], [46 + dx, 5 + dy],
              [40 + dx, 5 + dy], [40, 5], [6, 5], [6, 10], [0, 10]]
    sketch = tool("freeshape_sketch_add_polygon", document_id=doc_id, plane="Top",
                  points_mm=points, fixed_vertices=[0, 1, 2, 3, 6, 7, 8, 9],
                  constraints=[{"type": "length", "edges": [3], "value": 65},
                               {"type": "angle", "edges": [0, 3], "value": 65},
                               {"type": "parallel", "edges": [3, 5]},
                               {"type": "equal", "edges": [3, 5]}])
    assert sketch["degrees_of_freedom"] == 0
    assert sketch["regions"][0]["area_mm2"] == pytest.approx(430 + 6 * 65 * sin(a))
    dimension_id = next(item["id"] for item in sketch["constraints"] if item["type"] == "angle")
    extruded = tool("freeshape_feature_add_extrusion", document_id=doc_id,
                    sketch_id=sketch["feature_id"], depth=50)
    [part] = extruded["parts"]
    assert part["volume_mm3"] == pytest.approx(50 * (430 + 6 * 65 * sin(a)))
    listed = tool("freeshape_geometry_list_edges", document_id=doc_id, part_id=part["id"])
    edge = next(item for item in listed["edges"] if item["length_mm"] == pytest.approx(50)
                and item["convex"] and all(point[:2] == pytest.approx([0, 0])
                                           for point in item.get("endpoints_mm", []) or [[1, 1]]))
    invalid = rpc("tools/call", {
        "name": "freeshape_feature_add_fillet",
        "arguments": {"document_id": doc_id, "part_id": part["id"], "edge_ids": [edge["edge_id"]], "radius_mm": 100},
    })
    assert invalid["isError"]
    rounded = tool("freeshape_feature_add_fillet", document_id=doc_id, part_id=part["id"],
                   edge_ids=[edge["edge_id"]], radius_mm=2)
    assert not rounded["errors"]
    checkpoint = tool("freeshape_history_create", document_id=doc_id,
                      name="Phone stand at 65 degrees", note="Before changing the backrest")
    assert not checkpoint["auto"]

    changed = tool("freeshape_sketch_set_angle", document_id=doc_id, sketch_id=sketch["feature_id"],
                   constraint_id=dimension_id, angle_degrees=55)
    assert not changed["errors"] and changed["sketch"]["degrees_of_freedom"] == 0
    assert len(changed["sketch"]["regions"]) == 1
    assert rounded["feature_id"] in {item["id"] for item in changed["features"]}
    tip = changed["sketch"]["points_mm"][4]
    assert degrees(atan2(tip[1] - 5, tip[0] - 46)) == pytest.approx(55, abs=1e-5)
    expected = 50 * (430 + 6 * 65 * sin(radians(55)) - (4 - pi))
    assert changed["parts"][0]["volume_mm3"] == pytest.approx(expected, abs=1e-3)
    current_edges = tool("freeshape_geometry_list_edges", document_id=doc_id, part_id=part["id"])
    rounds = [edge for edge in current_edges["edges"] if edge.get("radius_mm") == pytest.approx(2)]
    assert len(rounds) == 2
    assert all(edge["circle_centre_mm"][:2] == pytest.approx([2, 2]) for edge in rounds)
    saved_revision = tool("freeshape_document_backing_file", document_id=doc_id)
    tool("freeshape_document_save", document_id=doc_id, **saved_revision)
    from freeshape import kernel as K

    saved = Document.load(str(path))
    assert not saved.errors
    assert K.volume(saved.state.parts[part["id"]].shape) == pytest.approx(expected, abs=1e-3)
    [saved_angle] = [constraint for constraint in saved.feature(sketch["feature_id"])["params"]["sketch"][
        "constraints"] if constraint["id"] == dimension_id]
    assert saved_angle["value"] == 55
    versions = tool("freeshape_history_list", document_id=doc_id)
    assert checkpoint in versions["versions"]
    assert any(version["auto"] for version in versions["versions"])
    restored = tool("freeshape_history_restore", document_id=doc_id, version_id=checkpoint["id"])
    assert not restored["errors"] and restored["parts"] == rounded["parts"]
    undone_restore = tool("freeshape_document_undo", document_id=doc_id)
    assert undone_restore["parts"] == changed["parts"]
    undone = tool("freeshape_document_undo", document_id=doc_id)
    assert undone["parts"] == rounded["parts"]
    latest = versions["versions"][-1]
    assert latest["auto"]
    resumed = tool("freeshape_history_restore", document_id=doc_id, version_id=latest["id"])
    assert resumed["parts"] == changed["parts"]
    protective = tool("freeshape_history_list", document_id=doc_id)["versions"][-1]
    assert protective["name"] == f"Before restoring {latest['name']}"
    returned = tool("freeshape_history_restore", document_id=doc_id, version_id=protective["id"])
    assert returned["parts"] == rounded["parts"]

def _verify_script_saved_links(tool, rpc, tmp_path, assembly_script, drawing_script):
    from uuid import uuid4

    from freeshape import script as FScript

    for kind, script_path in (("assembly", assembly_script), ("drawing", drawing_script)):
        text = script_path.read_text(encoding="utf-8")
        source_project = FScript.run_file(str(script_path))
        for document in source_project.documents():
            text = text.replace(document.uid, uuid4().hex)
        portable = tmp_path / f"{kind}-roundtrip.py"
        portable.write_text(text, encoding="utf-8")
        workspace = FScript.run_file(str(portable))
        assert not workspace.errors()
        paths = workspace.save(str(tmp_path / f"{kind}-script-output"))
        source, owner = (Path(path) for path in paths)
        source = source.rename(tmp_path / f"{kind}-script-part.fshape")
        owner = owner.rename(tmp_path / f"{kind}-script-owner{owner.suffix}")
        contents = json.loads(owner.read_text(encoding="utf-8"))
        links = [instance["source"] for instance in contents["instances"]] if kind == "assembly" else [contents["source"]]
        for link in links:
            link.pop("path", None)
            link.pop("relpath", None)
        owner.write_text(json.dumps(contents))
        malformed = tmp_path / f"{kind}-script-malformed{owner.suffix}"
        links[0]["path"] = ""
        malformed.write_text(json.dumps(contents))
        rejected = rpc("tools/call", {"name": f"freeshape_{kind}_open", "arguments": {"filename": malformed.name}})
        assert rejected["isError"]
        duplicate = tmp_path / f"{kind}-script-duplicate.fshape"
        shutil.copy(source, duplicate)
        rejected = rpc("tools/call", {"name": f"freeshape_{kind}_open", "arguments": {"filename": owner.name}})
        assert rejected["isError"]
        duplicate.rename(tmp_path / f"{kind}-script-output" / duplicate.name)
        reopened = tool(f"freeshape_{kind}_open", filename=owner.name)
        if kind == "assembly":
            assert not reopened["errors"] and len(reopened["instances"]) == 4
            assert sum(row["qty"] for row in reopened["bom"]) == 4
            backing = tool("freeshape_assembly_backing_file", document_id=reopened["document_id"])
            tool("freeshape_assembly_save", document_id=reopened["document_id"],
                 revision=reopened["revision"], **backing)
            saved_links = [item["source"] for item in json.loads(owner.read_text(encoding="utf-8"))["instances"]]
            assert all(link["relpath"] == source.name for link in saved_links)
        else:
            assert reopened["error"] is None
            assert reopened["dimensions"][0]["measurement_mm"] == pytest.approx(20)

def _verify_batch(tool, rpc, tmp_path):
    studio = tool("freeshape_document_new", kind="studio", name="Batch")
    summary = tool("freeshape_document_inspect", compact=True)
    assert "features" not in summary and summary["document_id"] == studio["document_id"]
    rectangle = dict(operation="sketch/add_rectangle", args=dict(plane="Top", width_mm=40, height_mm=20))
    extrude = dict(operation="feature/add_extrusion", args=dict(sketch_id={"from_step": 0}, depth=10),
                   expect=dict(solid_count=1, volume_mm3=8000))
    request = dict(document_id=studio["document_id"], if_revision=summary["revision"],
                   steps=[rectangle, extrude], operation_id="build-block")
    bad = dict(request, steps=[rectangle, dict(extrude, args={})], operation_id="bad-syntax")
    assert rpc("tools/call", {"name": "freeshape_document_batch", "arguments": bad})["isError"]
    assert tool("freeshape_document_inspect", compact=True) == summary
    built = tool("freeshape_document_batch", **request)
    assert built["committed"] == [0, 1]
    measured = tool("freeshape_geometry_measure", document_id=studio["document_id"], metrics=["area_mm2"])
    part, = measured["parts"]
    assert part["area_mm2"] == pytest.approx(2800)
    png = tool("freeshape_geometry_preview", document_id=studio["document_id"],
               part_ids=[part["part_id"]], view="isometric", filename="block.png")
    assert (tmp_path / png["filename"]).read_bytes().startswith(b"\x89PNG")
    timing = json.loads((tmp_path / "timings.jsonl").read_text().splitlines()[-1])
    assert timing["steps"] == 2 and timing["measurement_ms"] > 0 and timing["response_bytes"] > 0
    assert "args" not in timing and "document_id" not in timing
    doc_id = studio["document_id"]
    change = dict(document_id=doc_id, if_revision=built["revision"],
                  operation="feature/set_extrusion_depth",
                  args=dict(feature_id=built["steps"][1]["feature_id"], depth_mm=12),
                  expect=dict(volume_mm3=9500), delta=True)
    failed = rpc("tools/call", {"name": "freeshape_document_apply", "arguments": change})
    assert failed["isError"]
    detail, _ = json.JSONDecoder().raw_decode(failed["content"][0]["text"].split(" | ", 1)[1])
    assert detail["code"] == "EXPECTATION_FAILED" and detail["mutation"] == "rejected"
    assert detail["actual"] == pytest.approx(9600) and detail["revision"] == built["revision"]
    change["expect"]["volume_mm3"] = 9600
    edited = tool("freeshape_document_apply", **change)
    assert edited["delta"]["changed"][0]["volume_mm3"] == pytest.approx(1600)
    undo = tool("freeshape_document_undo", document_id=doc_id)
    assert undo["parts"][0]["volume_mm3"] == pytest.approx(8000)
    points = [(6, 6), (34, 6), (6, 14), (34, 14)]
    steps = []
    for x, y in points:
        steps.append(dict(operation="sketch/add_circle",
                          args=dict(plane="Top", center_x_mm=x, center_y_mm=y, diameter_mm=4)))
        steps.append(dict(operation="feature/add_through_hole",
                          args=dict(sketch_id={"from_step": len(steps)-1}, diameter_mm=4)))
    steps[-1]["expect"] = dict(volume_mm3=8000-160*pi)
    drilled = tool("freeshape_document_batch", document_id=doc_id, if_revision=undo["revision"], steps=steps)
    assert drilled["committed"] == list(range(8))
    target = dict(document_id=doc_id, part_id=part["part_id"])
    faces = tool("freeshape_geometry_topology", **target, kind="faces", surface="cylinder",
                 radius_mm=2, parallel=[0, 0, 1], tolerance_mm=.01)
    assert sorted(tuple(f["axis_point_mm"][:2]) for f in faces["items"]) == sorted(points)
    for x, y in points:
        result = tool("freeshape_geometry_passage", **target, start_mm=[x, y, -1],
                      end_mm=[x, y, 11], radius_mm=1.99)
        assert result["through_verified"]


def _verify_mesh(mesh, expected_volume, rel=0):
    from collections import Counter
    from struct import iter_unpack
    import numpy as np

    edges = Counter()
    volume = 0.
    for row in iter_unpack("<12fH", mesh[84:]):
        a, b, c = row[3:6], row[6:9], row[9:12]
        normal = np.cross(np.subtract(b, a), np.subtract(c, a))
        assert np.isfinite(row).all() and np.linalg.norm(normal) > 0
        edges.update([(a, b), (b, c), (c, a)])
        volume += np.dot(a, np.cross(b, c)) / 6
    assert all(n == edges[b, a] == 1 for (a, b), n in edges.items())
    assert volume == pytest.approx(expected_volume, abs=.001, rel=rel)


def _verify_enclosure(tool, tmp_path):
    from test_enclosure import save_enclosure

    variable = save_enclosure(tmp_path)
    assembly = tool("freeshape_assembly_open", filename="enclosure.fasm")
    assert not assembly["errors"] and len(assembly["instances"]) == 3

    def check(expected):
        report = tool("freeshape_assembly_clearance", document_id=assembly["document_id"],
                      revision=assembly["revision"], clearance_mm=.2,
                      instance_ids=[i["id"] for i in assembly["instances"]])
        lower, fit, upper = report["pairs"]
        assert lower["classification"] == upper["classification"] == "contact"
        assert fit["classification"] == expected
        assert fit["gap_mm"] == pytest.approx(.25 if expected == "clear" else 0)
        assert fit["common_mm3"] == pytest.approx(0 if expected == "clear" else 8*pi)

    check("clear")
    for height, expected in [(11.5, "overlap"), (10.75, "clear")]:
        base = tool("freeshape_document_open_studio", filename="base.fshape")
        tool("freeshape_document_apply", document_id=base["document_id"], if_revision=base["revision"],
             operation="feature/set_variable", args=dict(feature_id=variable, expression=f"{height} mm"),
             expect=dict(volume_mm3=1600+16*pi*(height-2)))
        previous = assembly["revision"]
        assembly = tool("freeshape_assembly_open", filename="enclosure.fasm")
        assert assembly["revision"] != previous
        check(expected)


def _verify_restart(tool, tmp_path):
    """Continue an agent thread from its native file after losing the whole worker."""
    studio = tool("freeshape_document_new", kind="studio", name="Spacer")
    doc_id = studio["document_id"]
    initial = tool("freeshape_document_inspect")
    built = tool("freeshape_document_batch", document_id=doc_id, if_revision=initial["revision"], steps=[
        dict(operation="feature/add_variable", args=dict(name="height", expression="10 mm")),
        dict(operation="sketch/add_rectangle", args=dict(plane="Top", width_mm=40, height_mm=20)),
        dict(operation="feature/add_extrusion", args=dict(sketch_id={"from_step": 1}, depth="#height"),
             expect=dict(volume_mm3=8000)),
    ])
    height = built["steps"][0]["feature_id"]
    saved = tool("freeshape_document_save_new", document_id=doc_id, filename="spacer.fshape")
    tool("games_kill", gameId="freeshape")
    tool("games_start", gameId="freeshape", timeout=15)
    reopened = tool("freeshape_document_open_studio", filename=saved["filename"])
    assert reopened["document_id"] == doc_id and reopened["revision"] != built["revision"]
    assert reopened["features"][0]["id"] == height and len(reopened["features"]) == 3
    assert reopened["parts"][0]["volume_mm3"] == pytest.approx(8000)
    tool("freeshape_document_apply", document_id=doc_id, if_revision=reopened["revision"],
         operation="feature/set_variable", args=dict(feature_id=height, expression="12 mm"),
         expect=dict(volume_mm3=9600, volume_change_mm3=1600))
    updated = tool("freeshape_document_save", document_id=doc_id, **saved)
    assert len(updated["features"]) == 3
    for extension in ("step", "stl"):
        filename = "spacer." + extension
        tool("freeshape_exchange_export_part", document_id=doc_id, part_id=updated["parts"][0]["id"],
             filename=filename)
        assert (tmp_path / filename).stat().st_size > 84
