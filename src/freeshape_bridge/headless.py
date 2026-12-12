"""Run native FreeShape documents under GABS without a desktop application."""
from concurrent.futures import Future
import json
import os
from pathlib import Path
from queue import SimpleQueue
import signal
import subprocess
import sys
from threading import Thread

import freeshape
from freeshape import features, kernel as K, script
from freeshape.assembly import AssemblyDoc
from freeshape.document import Document
from freeshape.drawing import DrawingDoc
from lib_gab import Server, Tool, ToolError

from . import __version__, files, tools


class Session(script.Workspace):
    """One document owner per process. Use FreeShape's native part and drawing resolvers."""

    headless = True

    def __init__(self):
        super().__init__()
        self.docs = {}
        self._loading = set()
        self._saved = {}
        self.new_document("studio", "Part Studio 1")

    def documents(self, kind=None):
        return [d for d in self.docs.values() if kind is None or d.kind == kind]

    def active_document(self):
        return self.doc

    def activate(self, doc):
        if self.docs.get(id(doc)) is not doc:
            raise ToolError("Document is no longer open.")
        if doc.kind in ("assembly", "drawing"):
            doc.refresh(notify=False)
        elif any(f["type"] == "derived" for f in doc.features):
            doc.rebuild()
        self.doc = doc

    def _open_in_tab(self, doc):
        if doc.kind == "studio" and self.studio_by_uid(doc.uid) is not None:
            raise ToolError("Another document with this ID is already open.")
        if doc.kind == "assembly" and doc.subs:
            raise ToolError("Open nested assemblies in desktop FreeShape.")
        if doc.path:
            self._drop_autosave(doc)
        self.docs[id(doc)] = doc
        self.doc = doc
        return doc

    def _drop_autosave(self, doc):
        # The desktop clears recovery files here. We only track the last saved bytes.
        self._saved[doc] = files.backing_file(doc)

    def new_document(self, kind, name):
        if kind == "studio":
            doc = Document()
        elif kind == "assembly":
            doc = AssemblyDoc()
            doc.resolver = self._resolve_source
        else:
            raise ToolError("Choose studio or assembly.")
        doc.name = name
        return self._open_in_tab(doc)

    def studio_by_uid(self, uid, path=None, load=False):
        doc = next((d for d in self.documents("studio") if uid and d.uid == uid), None)
        if doc is not None:
            if path and (not doc.path or Path(doc.path) != Path(path)):
                raise ToolError("The linked studio ID belongs to another open document.")
            return doc
        if not path:
            return None
        path = Path(path)
        target = files.workspace_file(path.name, {".fshape"})
        if path != target and path != Path(path.name):
            raise ToolError("A linked studio is outside the bridge directory.")
        for doc in self.documents("studio"):
            if doc.path and Path(doc.path) == target:
                if uid and uid != doc.uid:
                    raise ToolError("The linked studio ID changed.")
                return doc
        if not load or not target.is_file():
            return None
        if target in self._loading:
            raise ToolError("Circular Part Studio link.")
        self._loading.add(target)
        try:
            doc = Document.load(str(target))
            doc.name = target.stem
            if uid and uid != doc.uid:
                raise ToolError("The linked studio ID changed.")
            previous = self.doc
            self._open_in_tab(doc)
            self.doc = previous
            return doc
        finally:
            self._loading.remove(target)

    def studio(self, src):
        doc = self.studio_by_uid(src.get("uid"), src.get("path"), load=True)
        if doc is None:
            raise K.KernelError("The linked Part Studio is unavailable.")
        return doc

    def derived(self, params):
        studio = self.studio(params)
        state = studio.state_for(params.get("config"))
        wanted = {studio.part_id(pid) for pid in params.get("parts") or ["*"]}
        return [(p.name, p.shape, p.color, p.face_colors) for p in state.parts.values()
                if "*" in wanted or p.id in wanted]

    def _resolve_drawing_source(self, src):
        if src.get("kind") != "studio":
            raise ToolError("Choose a Part Studio drawing.")
        return self.resolve_drawing(src)

    def _resolve_source(self, src):
        # Normalize legacy part IDs before reporting them to the agent.
        studio = self.studio(src)
        src.update(part=studio.part_id(src.get("part")), uid=studio.uid,
                   studio_name=studio.name, path=studio.path)
        return self.resolve_part(src)

    def open(self, path, allow):
        if not allow(path):
            raise ToolError("Choose an existing document in the bridge directory.")
        if path.suffix.lower() == ".fshape":
            doc = self.studio_by_uid(None, str(path), load=True)
            self.activate(doc)
            return doc
        with path.open() as stream:
            data = json.load(stream)
        if path.suffix.lower() == ".fasm":
            for instance in data["instances"]:
                src = instance["source"]
                if src.get("kind") == "studio":
                    src["path"] = str(files.linked_path(src, path, ".fshape"))
            doc = AssemblyDoc.from_dict(data, str(path), resolver=self._resolve_source)
        elif path.suffix.lower() == ".fdwg":
            src = data["source"]
            src["path"] = str(files.linked_path(src, path, ".fshape"))
            doc = DrawingDoc.from_dict(data, str(path), resolver=self._resolve_drawing_source)
        else:
            raise ToolError("Unsupported document type.")
        return self._open_in_tab(doc)

    def present(self, document_id):
        doc = self.doc
        if doc.uid != document_id:
            raise ToolError("Inspect the active document before presenting it.")
        pending = [doc]
        seen = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            if current.dirty or not current.path:
                raise ToolError("Save the document and its linked studios before presenting.")
            if files.backing_file(current) != self._saved.get(current):
                raise ToolError("The backing file changed. Reopen it before presenting.")
            if current.kind == "studio":
                sources = [f["params"] for f in current.features if f["type"] == "derived"]
            elif current.kind == "assembly":
                sources = [i["source"] for i in current.instances if i["source"]["kind"] == "studio"]
            else:
                sources = [current.source]
            pending.extend(self.studio(src) for src in sources)
        return launch_desktop(files._document_file(doc))


def launch_desktop(path):
    # The desktop owns a separate copy. Never attach it to the worker's GABP session.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GABP_", "GABS_", "FREESHAPE_GABS_"))}
    for key in ("QT_QPA_PLATFORM", "FREESHAPE_SNAPSHOT", "FREESHAPE_PLUGINS"):
        env.pop(key, None)
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    # macOS can send a separate module name back to Qt as a FileOpen event.
    child = subprocess.Popen([sys.executable, "-I", "-mfreeshape", str(path)],
                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **options)
    Thread(target=child.wait, daemon=True).start()
    return dict(filename=path.name, pid=child.pid, status="launched")


def main():
    server = Server.from_environment("FreeShape", freeshape.__version__)
    session = Session()
    requests = SimpleQueue()

    def dispatch(work):
        result = Future()
        requests.put((work, result))
        return result.result()

    def status(args):
        if args:
            raise ToolError("Session status takes no arguments.")
        return dict(mode="headless", freeshape=freeshape.__version__, bridge=__version__,
                    desktop_loaded="freeshape.ui.mainwindow" in sys.modules,
                    widgets_loaded="PySide6.QtWidgets" in sys.modules)

    tools.register_tools(server, session, dispatch, host=session)
    server.register_tool(Tool("session/status", "Inspect headless mode and installed versions.",
                              tools._schema(), status))
    tools._register_document_tool(
        server, session, dispatch, "document/present",
        "Launch desktop FreeShape with the saved active file. Save linked studios first. "
        "Desktop edits are independent. The result confirms process launch only.",
        lambda doc: session.present(doc.uid), select=lambda host: host.doc)
    previous = features.LINKER
    features.LINKER = session.derived
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: requests.put(None))
    try:
        server.start()
        while (item := requests.get()) is not None:
            work, result = item
            try:
                result.set_result(work())
            except Exception as exc:
                result.set_exception(exc)
    finally:
        server.close()
        features.LINKER = previous


if __name__ == "__main__":
    main()
