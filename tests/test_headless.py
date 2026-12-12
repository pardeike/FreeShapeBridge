import sys

import pytest
from lib_gab import ToolError

from freeshape_bridge import assemblies, files, headless, tools


def test_present_requires_current_saved_files(tmp_path, monkeypatch):
    monkeypatch.setenv("FREESHAPE_BRIDGE_DIRECTORY", str(tmp_path))
    host = headless.Session()
    studio = host.doc
    sid = tools._rectangle(studio, "Top", 20, 10)["feature_id"]
    feature = tools._extrusion(studio, sid, 5)["feature_id"]
    target = tmp_path / "plate.fshape"
    files.save_new(studio, target)
    host._drop_autosave(studio)
    assembly = host.new_document("assembly", "Fixture")
    assemblies.insert_part(host, assembly, target.name, next(iter(studio.state.parts)),
                           assemblies.revision(assembly))
    saved = tmp_path / "fixture.fasm"
    files.save_new(assembly, saved)
    host._drop_autosave(assembly)
    launched = []
    monkeypatch.setattr(headless, "launch_desktop", launched.append)
    with pytest.raises(ToolError, match="active"):
        host.present(studio.uid)
    host.present(assembly.uid)
    assert launched == [saved]
    tools._depth(studio, feature, 7)
    with pytest.raises(ToolError, match="Save"):
        host.present(assembly.uid)
    files.save(studio, **files.backing_file(studio))
    host._drop_autosave(studio)
    target.write_bytes(b"external edit")
    with pytest.raises(ToolError, match="changed"):
        host.present(assembly.uid)
    assert launched == [saved]


def test_desktop_launch_is_independent(monkeypatch, tmp_path):
    captured = {}

    class Process:
        pid = 123

        def wait(self):
            return 0

    def start(command, **kwargs):
        captured.update(command=command, **kwargs)
        return Process()

    for key in ("GABP_TOKEN", "GABP_SERVER_PORT", "GABS_GAME_ID", "FREESHAPE_GABS_AUTOSTART",
                "FREESHAPE_PLUGINS", "QT_QPA_PLATFORM"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setattr(headless.subprocess, "Popen", start)
    path = tmp_path / "a model.fshape"
    result = headless.launch_desktop(path)
    assert result == dict(filename=path.name, pid=123, status="launched")
    assert captured["command"] == [sys.executable, "-I", "-mfreeshape", str(path)]
    assert not any(key.startswith(("GABP_", "GABS_", "FREESHAPE_GABS_")) for key in captured["env"])
    assert not {"FREESHAPE_PLUGINS", "QT_QPA_PLATFORM"} & captured["env"].keys()


def test_linked_sources_stay_in_workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setenv("FREESHAPE_BRIDGE_DIRECTORY", str(root))
    host = headless.Session()
    original = host.doc
    with pytest.raises(ToolError, match="outside"):
        host.studio_by_uid(None, str(tmp_path / "outside.fshape"), load=True)
    assert host.documents() == [original] and host.doc is original
