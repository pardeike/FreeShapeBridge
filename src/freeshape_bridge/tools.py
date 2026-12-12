"""Part Studio tools. Call these on FreeShape's main thread."""

from copy import deepcopy
from math import isfinite
from uuid import uuid4

from freeshape import features as F, kernel as K
from freeshape.document import Document
from freeshape.sketch import ORIGIN, Sketch
from lib_gab import Tool, ToolError

from . import analysis, manufacturing, assemblies, batch, checked, clearance, drawings, files, geometry, outcomes, plugin_features, polygons, preview, project_script, sheets, studios, topology, trials, versions, verification


def _schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _document(window):
    doc = window.doc
    if not isinstance(doc, Document):
        raise ToolError("Open a Part Studio in FreeShape.")
    return doc


def _inspect(window):
    doc = _document(window)
    return {
        "document_id": doc.uid,
        "revision": verification.revision(doc),
        "name": doc.name,
        "dirty": doc.dirty,
        "configuration": doc.active_config(),
        "configurations": doc.config_names(),
        "rollback_index": doc.rollback,
        "features": [
            {"id": feature["id"], "name": feature["name"], "type": feature["type"],
             "suppressed": feature.get("suppressed", False),
             "depth_mm": feature["params"].get("depth", 10) if feature["type"] == "extrude" else None}
            for feature in doc.features
        ],
        "parts": [{"id": part.id, "name": part.name, "volume_mm3": K.volume(part.shape)}
                  for part in doc.state.parts.values()],
        "errors": dict(doc.errors),
    }


def _set_extrusion_depth(window, args):
    doc = _document(window)
    if set(args) != {"document_id", "feature_id", "depth_mm"}:
        raise ToolError("Provide document_id, feature_id, and depth_mm.")
    _require_edit(window, doc, args["document_id"])
    _depth(doc, args["feature_id"], args["depth_mm"])
    return _inspect(window)


def _depth(doc, feature_id, depth_mm):
    depth = depth_mm
    if type(depth) not in (float, int) or not 0 < depth <= 1e9 or not isfinite(depth):
        raise ToolError("Depth must be greater than zero and at most 1e9 mm.")
    index = doc.feature_index(feature_id)
    if index is None or not 0 <= index < doc.active_count():
        raise ToolError("Select an active extrusion.")
    feature = deepcopy(doc.features[index])
    params = feature["params"]
    effective = doc._configured(feature, doc._config_row())
    if (feature["type"] != "extrude" or effective.get("suppressed")
            or params.get("end", "blind") not in {"blind", "symmetric"}):
        raise ToolError("Select an active, unsuppressed blind or symmetric extrusion.")
    if isinstance(params.get("depth"), str):
        raise ToolError("This extrusion depth uses an expression. Edit the expression in FreeShape.")
    params["depth"] = depth
    doc.replace_feature(feature)
    return {"feature_id": feature_id}


def _require_edit(window, doc, document_id):
    if doc.uid != document_id:
        raise ToolError("The active document changed. Inspect it again.")
    _require_idle(window)


def _require_idle(window):
    if getattr(window, "headless", False):
        return
    from PySide6.QtWidgets import QApplication
    if window.mode != "idle" or QApplication.activeModalWidget() is not None:
        raise ToolError("Finish the current FreeShape edit first.")


def _add_feature(doc, kind, /, *, validate_state=None, expected_regions=1, **params):
    feature = doc.make_feature(kind)
    feature["params"].update(params)
    index = doc.insert_index()
    state, error = doc.preview(feature, index)
    if error:
        raise ToolError(error)
    if kind == "sketch" and len(state.sketches[feature["id"]].regions) != expected_regions:
        if expected_regions == 0:
            raise ToolError("The path must not enclose a region.")
        raise ToolError("The sketch must produce one closed region.")
    if validate_state is not None:
        validate_state(state)
    doc.add_feature(feature, index)
    return feature["id"]


def _positive_mm(value):
    return type(value) in (float, int) and 0 < value <= 1e9 and isfinite(value)


def _rectangle(doc, plane, width_mm, height_mm):
    if plane not in ("Top", "Front", "Right"):
        raise ToolError("Choose Top, Front, or Right.")
    if not _positive_mm(width_mm) or not _positive_mm(height_mm):
        raise ToolError("Width and height must be greater than zero and at most 1e9 mm.")
    sketch = Sketch()
    a = sketch.add_point(0, 0)
    b = sketch.add_point(width_mm, 0)
    c = sketch.add_point(width_mm, height_mm)
    d = sketch.add_point(0, height_mm)
    lines = [sketch.add_line(start, end) for start, end in ((a, b), (b, c), (c, d), (d, a))]
    for line, direction in zip(lines, ("horizontal", "vertical", "horizontal", "vertical")):
        sketch.add_constraint(direction, line)
    sketch.add_constraint("coincident", a, ORIGIN)
    sketch.add_constraint("distance", lines[0], value=width_mm)
    sketch.add_constraint("distance", lines[1], value=height_mm)
    if not sketch.solve() or sketch.status["dof"]:
        raise ToolError("FreeShape could not fully constrain the rectangle.")
    feature_id = _add_feature(doc, "sketch", plane={"kind": "std", "name": plane},
                              sketch=sketch.to_dict())
    return {"feature_id": feature_id, "degrees_of_freedom": sketch.status["dof"],
            "regions": [{"area_mm2": K.face_info(region)["area"]}
                        for region in doc.state.sketches[feature_id].regions]}


def _variable(doc, name, expression):
    if not isinstance(name, str) or not name or not name.replace("_", "a").isalnum() or name[0].isdigit():
        raise ToolError("Use letters, digits, and underscores for the variable name. Start with a letter or underscore.")
    if name in doc.state.vars:
        raise ToolError("This variable already exists.")
    if not isinstance(expression, str) or not expression.strip():
        raise ToolError("Provide a value or expression for the variable.")
    feature_id = _add_feature(doc, "variable", name=name, expr=expression)
    return {"feature_id": feature_id, "name": name, "value": doc.state.vars[name]}


def _set_variable(doc, feature_id, expression):
    if not isinstance(expression, str) or not expression.strip():
        raise ToolError("Provide a value or expression for the variable.")
    index = doc.feature_index(feature_id)
    if index is None or index >= doc.active_count() or doc.features[index]["type"] != "variable":
        raise ToolError("Select an active variable feature.")
    feature = deepcopy(doc.features[index])
    feature["params"]["expr"] = expression
    effective = doc._configured(feature, doc._config_row())
    if effective.get("suppressed") or effective["params"]["expr"] != expression:
        raise ToolError("The active configuration suppresses or overrides this variable.")
    _replace_checked(doc, index, feature)
    name = str(feature["params"]["name"]).strip().lstrip("#")
    return {"feature_id": feature_id, "value": doc.state.vars[name]}



def _replace_checked(doc, index, feature, *, require_one_region=False):
    feature_id = feature["id"]
    features = list(doc.features)
    features[index] = feature
    errors = {}
    state = doc.compute(features, doc.active_count(), errors)
    for failed_id, error in errors.items():
        if failed_id == feature_id or error != doc.errors.get(failed_id):
            raise ToolError(f"{failed_id}: {error}")
    if require_one_region:
        result = state.sketches.get(feature_id)
        if result is None or len(result.regions) != 1:
            raise ToolError("The edited sketch must still have one closed region.")
    doc.replace_feature(feature)


def _circle(doc, plane, center_x_mm, center_y_mm, diameter_mm):
    if plane not in ("Top", "Front", "Right"):
        raise ToolError("Choose Top, Front, or Right.")
    center = [center_x_mm, center_y_mm]
    if not all(type(v) in (float, int) and -1e9 <= v <= 1e9 for v in center):
        raise ToolError("Provide finite sketch coordinates between -1e9 and 1e9 mm.")
    if not _positive_mm(diameter_mm):
        raise ToolError("Provide a positive diameter of at most 1e9 mm.")
    sketch = Sketch()
    point = sketch.add_point(*center)
    circle = sketch.add_circle(point, diameter_mm / 2)
    sketch.add_constraint("fix", point, value=center)
    sketch.add_constraint("diameter", circle, value=diameter_mm)
    if not sketch.solve() or sketch.status["dof"]:
        raise ToolError("FreeShape could not fully constrain the circle.")
    feature_id = _add_feature(doc, "sketch", plane={"kind": "std", "name": plane},
                              sketch=sketch.to_dict())
    return {"feature_id": feature_id, "degrees_of_freedom": sketch.status["dof"]}


def _part_volume_change(doc, part_id, operation):
    if not isinstance(part_id, str) or part_id not in doc.state.parts:
        raise ToolError("Select an existing target part.")
    before = K.volume(doc.state.parts[part_id].shape)

    def validate(state):
        if set(state.parts) != set(doc.state.parts):
            raise ToolError("The operation must change the target and preserve all part IDs.")
        delta = K.volume(state.parts[part_id].shape) - before
        if (delta if operation == "add" else -delta) <= 1e-8:
            raise ToolError("The operation must change the target part's volume.")

    return validate


def _through_hole(doc, sketch_id, diameter_mm):
    if not isinstance(sketch_id, str) or sketch_id not in doc.state.sketches:
        raise ToolError("Select an active sketch with point or circle centres.")
    if not _positive_mm(diameter_mm):
        raise ToolError("Provide a positive diameter of at most 1e9 mm.")
    if len(doc.state.parts) != 1:
        raise ToolError("Use a single solid for this hole. Use a scoped extrusion cut for multiple parts.")
    target = next(iter(doc.state.parts))
    feature_id = _add_feature(doc, "hole", sketch=sketch_id, standard="custom", style="simple",
                              end="through", diameter=diameter_mm,
                              validate_state=_part_volume_change(doc, target, "remove"))
    return {"feature_id": feature_id}


def _extrude_into_part(doc, sketch_id, depth, operation, part_id):
    if operation not in ("add", "remove"):
        raise ToolError("Choose add or remove.")
    return _extrusion(doc, sketch_id, depth, operation, part_id)

def _extrusion(doc, sketch_id, depth, operation="new", part_id=None):
    if not isinstance(sketch_id, str):
        raise ToolError("Provide a sketch feature ID.")
    sketch = doc.state.sketches.get(sketch_id)
    if sketch is None or len(sketch.regions) != 1:
        raise ToolError("Select an active sketch with one closed region.")
    if not isinstance(depth, str) and not _positive_mm(depth):
        raise ToolError("Provide a positive depth in mm or a FreeShape expression.")
    try:
        effective = F.prepare({"type": "extrude", "params": {"depth": depth}}, doc.state)["params"]["depth"]
    except K.KernelError as error:
        raise ToolError(str(error)) from None
    if not _positive_mm(effective):
        raise ToolError("Depth must evaluate to a positive value of at most 1e9 mm.")
    validate = _part_volume_change(doc, part_id, operation) if operation != "new" else None
    feature_id = _add_feature(doc, "extrude", regions=[F.region_ref(doc.state, sketch_id, sketch.regions[0])],
                              depth=depth, op=operation, scope=[part_id] if validate else [],
                              validate_state=validate)
    return {"feature_id": feature_id}


def _add_sheet_base(doc, sketch_id, thickness_mm, radius_mm, k_factor):
    if not (_positive_mm(thickness_mm) and _positive_mm(radius_mm)
            and type(k_factor) in (int, float) and 0 < k_factor <= 1):
        raise ToolError("Provide a positive thickness and radius in mm and a K-factor between 0 and 1.")
    sketch = doc.state.sketches.get(sketch_id) if isinstance(sketch_id, str) else None
    if sketch is None or len(sketch.regions) != 1:
        raise ToolError("Select an active sketch with one closed region.")
    existing = set(doc.state.sheet)
    feature_id = _add_feature(doc, "sm_base", regions=[F.region_ref(doc.state, sketch_id, sketch.regions[0])],
                              thickness=thickness_mm, radius=radius_mm, k=k_factor)
    part_id, = set(doc.state.sheet) - existing
    return {"feature_id": feature_id, **sheets.describe(doc, part_id)}


def _add_sheet_flange(doc, part_id, edge_id, length_mm, angle_degrees):
    if (not _positive_mm(length_mm) or type(angle_degrees) not in (int, float)
            or not 0 < angle_degrees < 180):
        raise ToolError("Provide a positive length in mm and an angle between 0 and 180 degrees.")
    edge = sheets.flange_reference(doc, part_id, edge_id)
    feature_id = _add_feature(doc, "sm_flange", edges=[edge], length=length_mm, angle=angle_degrees)
    return {"feature_id": feature_id, **sheets.describe(doc, part_id)}


def _import_step(doc, filename):
    return {"feature_id": _add_feature(doc, "import", **files.read_step(filename))}


def _undo(doc):
    if not doc.can_undo():
        raise ToolError("This document has no edits to undo.")
    doc.undo()
    return {}


def _register_document_tool(server, window, dispatch, tool_name, description, edit, *, select=_document, describe=None, **properties):
    def run(args):
        if set(args) != {"document_id", *properties}:
            raise ToolError("Provide exactly the arguments described for this tool.")

        def on_main_thread():
            doc = select(window)
            _require_edit(window, doc, args["document_id"])
            result = edit(doc, **{key: args[key] for key in properties})
            return {**describe(window), **result} if describe else result

        return dispatch(on_main_thread)

    server.register_tool(Tool(tool_name, description, _schema(document_id={"type": "string"}, **properties), run))


def register_tools(server, window, dispatch, host=None):
    if host is not None:
        handles = {}

        def open_documents():
            # Hold only open documents. A reopened copy gets its own handle.
            docs = host.documents()
            current = {doc: handles.get(doc) or uuid4().hex for doc in docs}
            handles.clear()
            handles.update(current)
            return docs

        def document_entry(doc):
            return {"handle": handles[doc], "document_id": doc.uid, "kind": doc.kind,
                    "name": doc.name, "dirty": doc.dirty, "active": doc is host.active_document()}

        def list_documents():
            return {"documents": [document_entry(doc) for doc in open_documents()]}

        def activate(handle):
            _require_idle(window)
            for doc in open_documents():
                if handles[doc] == handle:
                    host.activate(doc)
                    return document_entry(doc)
            raise ToolError("That document is no longer open. List documents again.")

        def new_document(kind, name):
            _require_idle(window)
            if kind not in {"studio", "assembly"} or not isinstance(name, str) or not name.strip():
                raise ToolError("Provide a nonempty name and choose studio or assembly.")
            doc = host.new_document(kind, name.strip())
            open_documents()
            return document_entry(doc)

        server.register_tool(Tool(
            "document/list", "List open FreeShape tabs and their session handles in tab order.",
            _schema(), lambda args: dispatch(list_documents),
        ))
        server.register_tool(Tool(
            "document/activate", "Activate an open FreeShape tab by its session handle.",
            _schema(handle={"type": "string"}), lambda args: dispatch(lambda: activate(args["handle"])),
        ))
        server.register_tool(Tool(
            "document/new", "Create and activate an empty Part Studio or assembly in a new tab.",
            _schema(kind={"type": "string", "enum": ["studio", "assembly"]}, name={"type": "string"}),
            lambda args: dispatch(lambda: new_document(args["kind"], args["name"])),
        ))

    outcomes.register(server, window, dispatch, batch)

    server.register_tool(Tool(
        "configuration/probe", "Test up to 16 sets of variable expressions by feature ID on isolated copies. "
        "Check each case for failed features before applying a change.",
        trials.schema(), lambda args: dispatch(lambda: trials.probe(window, args)),
    ))

    def query_tool(name, description, handler, required, optional=None, select=_document):
        properties = {"document_id": {"type": "string"}, **required}
        schema = _schema(**properties)
        schema["properties"].update(optional or {})

        def run(args):
            if not set(schema["required"]) <= args.keys() <= schema["properties"].keys():
                raise ToolError("Check required and optional arguments in the tool schema.")

            def on_main_thread():
                doc = select(window)
                _require_edit(window, doc, args["document_id"])
                return handler(doc, **{k: v for k, v in args.items() if k != "document_id"})

            return dispatch(on_main_thread)

        server.register_tool(Tool(name, description, schema, run))

    manufacturing.register(query_tool)
    analysis.register(server, window, dispatch)
    query_tool("view/save", "Save an orthographic direction as a new named view in the studio. "
               "Direction points from the model to the viewer.", preview.save_view,
               dict(name={"type":"string"}, direction=dict(type="array", minItems=3, maxItems=3,
                                                           items={"type": "number"})))
    query_tool("view/list", "List saved camera names for geometry/preview.", lambda doc: dict(
        names=list(doc.named_views)), {})
    vector = dict(type="array", minItems=3, maxItems=3, items={"type": "number"})
    text = {"type": "string"}
    number = {"type": "number"}
    query_tool("geometry/preview", "Write a fitted orthographic PNG. Use front, right, top, isometric or named:NAME. "
               "Select fewer parts if the mesh is too large.", preview.render,
               dict(part_ids=dict(type="array", minItems=1, maxItems=16, items=text),
                    view=text, filename=text))
    query_tool("geometry/topology", "Filter current faces or edges in studio mm. Repeat with cursor for more. "
               "Refresh after edits and select explicit edge IDs.",
               topology.query, dict(part_id=text, kind={"enum": ["faces", "edges"]}),
               dict(surface=text, parallel=vector, radius_mm=number, tolerance_mm=number,
                    length_mm=number, cursor=text, limit={"type": "integer", "minimum": 1, "maximum": 100}))
    query_tool("geometry/section", "Inspect studio curves at a signed offset (Top +Z, Front -Y, Right +X). "
               "Two parts include minimum outline distance in that slice only. Check overlap separately.",
               topology.section, dict(part_ids=dict(type="array", minItems=1, maxItems=2,
                                                    uniqueItems=True, items=text),
                                      plane={"enum": ["Top", "Front", "Right"]}, offset_mm=number))
    query_tool("geometry/passage", "Span the part in studio mm. Check through_verified for a bore. A clear path can miss the part.",
               topology.passage, dict(part_id=text, start_mm=vector, end_mm=vector, radius_mm=number))
    query_tool("sketch/inspect", "Check sketch constraints, regions in mm² and driving expressions.",
               topology.sketch, dict(sketch_id=text))

    query_tool("assembly/clearance", "Measure gaps in mm and overlap in mm³ between instances. "
               "Angles sample relative hinge poses only. Check truncated and indeterminate pairs.",
               clearance.check, dict(instance_ids=dict(type="array", minItems=1, uniqueItems=True, items=text),
                                     revision=text, clearance_mm=number),
               dict(tolerance_mm=number, against_rest={"type": "boolean"},
                    exclude=dict(type="array", items=dict(type="array", minItems=2, maxItems=2, items=text)),
                    limit=dict(type="integer", minimum=1, maximum=64), mate_id=text,
                    angles_degrees=dict(type="array", minItems=1, maxItems=12, items=number)),
               select=assemblies.active)

    measure_schema = _schema(document_id={"type": "string"})
    measure_schema["properties"].update(
        part_ids={"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string"}},
        metrics={"type": "array", "minItems": 1, "uniqueItems": True,
                 "items": {"type": "string", "enum": list(verification.METRICS)}})

    def measure(args):
        if "document_id" not in args or args.keys() - measure_schema["properties"].keys():
            raise ToolError("Provide document_id and optional part_ids and metrics.")
        for key in ("part_ids", "metrics"):
            if key in args:
                verification.strings(args[key], key)

        def on_main_thread():
            doc = _document(window)
            _require_edit(window, doc, args["document_id"])
            return verification.measure(doc, args.get("part_ids"), args.get("metrics"))

        return dispatch(on_main_thread)

    server.register_tool(Tool(
        "geometry/measure", "Measure selected Part Studio parts or all parts in mm. Inspect again for current IDs.",
        measure_schema, measure,
    ))

    selectable = ["features", "parts", "dirty", "configuration", "configurations", "rollback_index", "name"]

    def inspect(args):
        if not args:
            return dispatch(lambda: _inspect(window))
        if args.keys() - {"compact", "fields"} or type(args.get("compact", False)) is not bool:
            raise ToolError("Provide optional compact and fields.")
        fields = args.get("fields", ["parts"] if args.get("compact") else selectable)
        if set(verification.strings(fields, "fields")) - set(selectable):
            raise ToolError("Unknown inspection field.")

        def on_main_thread():
            doc = _document(window)
            view = _inspect(window)
            result = {key: view[key] for key in ["document_id", "revision", "errors", *fields]}
            result.update(warnings=[], feature_ids=[f["id"] for f in doc.features],
                          part_ids=list(doc.state.parts))
            return result
        return dispatch(on_main_thread)

    server.register_tool(Tool(
        "document/inspect", "Inspect the active Part Studio, revision, parts and rebuild errors. "
        "Use compact to omit the feature tree.",
        checked.object_schema(dict(compact={"type": "boolean"},
                                   fields=dict(type="array", items={"enum": selectable}))), inspect,
    ))
    server.register_tool(Tool(
        "feature/set_extrusion_depth",
        "Set the depth of an existing blind or symmetric extrusion in mm. Returns the model and any rebuild errors.",
        _schema(document_id={"type": "string"}, feature_id={"type": "string"},
                depth_mm={"type": "number", "exclusiveMinimum": 0, "maximum": 1e9}),
        lambda args: dispatch(lambda: _set_extrusion_depth(window, args)),
    ))
    _register_document_tool(server, window, dispatch, "sketch/add_rectangle",
                   "Create a fully constrained rectangle on a standard plane.", _rectangle,
                   plane={"enum": ["Top", "Front", "Right"], "type": "string"},
                   width_mm={"type": "number", "exclusiveMinimum": 0, "maximum": 1e9},
                   height_mm={"type": "number", "exclusiveMinimum": 0, "maximum": 1e9})
    _register_document_tool(server, window, dispatch, "sketch/add_circle",
                   "Create a fully constrained circle on a standard plane.",
                   _circle, plane={"type": "string", "enum": ["Top", "Front", "Right"]},
                   center_x_mm={"type": "number"}, center_y_mm={"type": "number"},
                   diameter_mm={"type": "number", "exclusiveMinimum": 0, "maximum": 1e9})
    _register_document_tool(server, window, dispatch, "feature/add_through_hole",
                   "Drill a simple through hole in a single solid at each centre in an active sketch.",
                   _through_hole, describe=_inspect, sketch_id={"type": "string"},
                   diameter_mm={"type": "number", "exclusiveMinimum": 0, "maximum": 1e9})
    _register_document_tool(server, window, dispatch, "feature/extrude_into_part",
                   "Add or remove an extruded sketch region on one selected part.",
                   _extrude_into_part, describe=_inspect, sketch_id={"type": "string"},
                   depth={"type": ["number", "string"]}, operation={"type": "string", "enum": ["add", "remove"]},
                   part_id={"type": "string"})
    _register_document_tool(server, window, dispatch, "feature/add_variable",
                   "Create a named FreeShape variable from a value or expression.", _variable,
                   name={"type": "string"}, expression={"type": "string"})
    _register_document_tool(server, window, dispatch, "feature/set_variable",
                   "Change an existing variable and rebuild the features that depend on it.", _set_variable,
                   describe=_inspect, feature_id={"type": "string"}, expression={"type": "string"})
    _register_document_tool(server, window, dispatch, "feature/add_extrusion",
                   "Extrude the single region of a sketch into a new solid. Depth is in mm or a FreeShape expression.",
                   _extrusion, describe=_inspect, sketch_id={"type": "string"},
                   depth={"type": ["number", "string"]})
    _register_document_tool(server, window, dispatch, "document/undo",
                   "Undo the last edit in the active Part Studio.", _undo, describe=_inspect)
    def save(doc, filename, disk_revision):
        result = files.save(doc, filename, disk_revision)
        window._drop_autosave(doc)
        return result

    def save_new_studio(doc, filename):
        target = files.workspace_file(filename, {".fshape"})
        result = files.save_new(doc, target)
        window._drop_autosave(doc)
        return result

    _register_document_tool(server, window, dispatch, "document/save_new",
                   "Save the active untitled Part Studio to a new file in the bridge directory.",
                   save_new_studio, filename={"type": "string"})
    _register_document_tool(server, window, dispatch, "document/backing_file",
                   "Read the filename and disk revision for a Part Studio saved in the bridge directory.",
                   files.backing_file)
    _register_document_tool(server, window, dispatch, "document/save",
                   "Save the active Part Studio if its backing file still matches the supplied disk revision.",
                   save, describe=_inspect, filename={"type": "string"}, disk_revision={"type": "string"})
    _register_document_tool(server, window, dispatch, "exchange/export_part",
                   "Export one part to a new STEP or STL file in the bridge directory.", files.export_part,
                   part_id={"type": "string"}, filename={"type": "string"})
    _register_document_tool(server, window, dispatch, "exchange/import_step",
                   "Import a STEP file from the bridge directory into the active Part Studio.", _import_step,
                   describe=_inspect, filename={"type": "string"})

    def open_assembly(args):
        if set(args) != {"filename"}:
            raise ToolError("Provide the assembly filename.")

        def on_main_thread():
            _require_idle(window)
            return assemblies.open_file(window, args["filename"], host=host)

        return dispatch(on_main_thread)

    def inspect_assembly(args):
        if args:
            raise ToolError("This tool takes no arguments.")
        return dispatch(lambda: assemblies.describe(window))

    server.register_tool(Tool("assembly/open", "Open an assembly in the bridge directory.",
                              _schema(filename={"type": "string"}), open_assembly))
    server.register_tool(Tool("assembly/inspect", "Inspect assembly instances, mates, and bill of materials.",
                              _schema(), inspect_assembly))
    _register_document_tool(
        server, window, dispatch, "assembly/insert_part",
        "Insert a linked part from a saved Part Studio in the bridge directory.",
        lambda doc, **args: assemblies.insert_part(window, doc, **args),
        select=assemblies.active, describe=assemblies.describe, filename={"type": "string"},
        part_id={"type": "string"}, revision={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "assembly/fasten_origins",
        "Fasten an unmated instance's origin and axes to those of a fixed base.",
        assemblies.fasten_origins, select=assemblies.active, describe=assemblies.describe,
        base_id={"type": "string"}, moving_id={"type": "string"}, revision={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "assembly/undo", "Undo the latest edit in the active assembly.",
        assemblies.undo, select=assemblies.active, describe=assemblies.describe, revision={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "assembly/turn_revolute",
        "Turn a solved revolute mate by the given angle in degrees.",
        assemblies.turn_revolute, select=assemblies.active, describe=assemblies.describe,
        mate_id={"type": "string"}, degrees={"type": "number", "minimum": -360, "maximum": 360},
        revision={"type": "string"},
    )

    _register_document_tool(
        server, window, dispatch, "assembly/turn_revolute_isolated",
        "Turn one revolute mate by a relative angle and preserve every other mate's pose. "
        "The hinge must separate two groups with no other mate path between them.",
        assemblies.turn_revolute_isolated, select=assemblies.active, describe=assemblies.describe,
        mate_id={"type": "string"}, degrees={"type": "number", "minimum": -360, "maximum": 360},
        revision={"type": "string"},
    )

    _register_document_tool(
        server, window, dispatch, "assembly/slide_isolated",
        "Move one slider by a relative distance along its axis and preserve every other mate's pose. "
        "The slider must separate two groups with no other mate path between them.",
        assemblies.slide_isolated, select=assemblies.active, describe=assemblies.describe,
        mate_id={"type": "string"}, distance_mm={"type": "number", "minimum": -1e9, "maximum": 1e9},
        revision={"type": "string"},
    )

    def create_drawing(args):
        if set(args) != {"filename", "part_id"}:
            raise ToolError("Provide the Part Studio filename and part ID.")

        def on_main_thread():
            _require_idle(window)
            return drawings.create(window, **args)

        return dispatch(on_main_thread)

    def inspect_drawing(args):
        if args:
            raise ToolError("This tool takes no arguments.")
        return dispatch(lambda: drawings.describe(window))

    server.register_tool(Tool(
        "drawing/create", "Create a drawing of one part from a saved Part Studio.",
        _schema(filename={"type": "string"}, part_id={"type": "string"}), create_drawing,
    ))
    server.register_tool(Tool("drawing/inspect", "Inspect the active drawing and its dimensions.",
                              _schema(), inspect_drawing))
    _register_document_tool(
        server, window, dispatch, "drawing/add_base_view",
        "Add a standard view at the given paper coordinates in mm.",
        drawings.add_base_view, select=drawings.active, describe=drawings.describe,
        orientation={"type": "string", "enum": list(drawings.ORIENTATIONS)},
        paper_x_mm={"type": "number"}, paper_y_mm={"type": "number"}, revision={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "drawing/dimension_span",
        "Measure the horizontal or vertical span between extreme model vertices in a base view.",
        drawings.dimension_span, select=drawings.active, describe=drawings.describe,
        view_id={"type": "string"}, axis={"type": "string", "enum": ["horizontal", "vertical"]},
        revision={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "drawing/export_dxf",
        "Export the exact geometry and dimensions of the drawing to a new DXF.",
        drawings.write_dxf, select=drawings.active, filename={"type": "string"}, revision={"type": "string"},
    )

    _register_document_tool(
        server, window, dispatch, "sheet/add_base",
        "Create a sheet metal base from a sketch with one closed region.",
        _add_sheet_base, sketch_id={"type": "string"}, thickness_mm={"type": "number", "exclusiveMinimum": 0},
        radius_mm={"type": "number", "exclusiveMinimum": 0},
        k_factor={"type": "number", "exclusiveMinimum": 0, "maximum": 1},
    )
    _register_document_tool(
        server, window, dispatch, "sheet/list_edges",
        "List straight boundary edges of sheet panels by ID and endpoints.",
        sheets.list_edges, part_id={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "sheet/add_flange",
        "Add a flange to a listed sheet edge.",
        _add_sheet_flange, part_id={"type": "string"}, edge_id={"type": "string"},
        length_mm={"type": "number", "exclusiveMinimum": 0},
        angle_degrees={"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 180},
    )
    _register_document_tool(
        server, window, dispatch, "sheet/export_flat",
        "Export the flattened sheet with cut geometry and bend lines to a new DXF.",
        sheets.export_flat, part_id={"type": "string"}, filename={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "sheet/nest",
        "Lay out copies of a flattened sheet on stock and export a new DXF.",
        sheets.nest, part_id={"type": "string"}, quantity={"type": "integer", "minimum": 1, "maximum": 100},
        width_mm={"type": "number", "exclusiveMinimum": 0}, height_mm={"type": "number", "exclusiveMinimum": 0},
        spacing_mm={"type": "number", "minimum": 0}, margin_mm={"type": "number", "minimum": 0},
        filename={"type": "string"},
    )

    def save_new_assembly(doc, filename, revision):
        target = files.workspace_file(filename, {".fasm"})
        assemblies.validate_save(window, doc, revision, owner=target)
        result = files.save_new(doc, target)
        window._drop_autosave(doc)
        return result

    _register_document_tool(
        server, window, dispatch, "assembly/save_new",
        "Save the active untitled assembly to a new file in the bridge directory.",
        save_new_assembly, select=assemblies.active, filename={"type": "string"},
        revision={"type": "string"},
    )

    def save_assembly(doc, filename, disk_revision, revision):
        assemblies.validate_save(window, doc, revision)
        return save(doc, filename, disk_revision)

    _register_document_tool(
        server, window, dispatch, "assembly/backing_file",
        "Read the filename and disk revision for the active assembly.",
        files.backing_file, select=assemblies.active,
    )
    _register_document_tool(
        server, window, dispatch, "assembly/save",
        "Save the active assembly if its model and backing file still match the supplied revisions.",
        save_assembly, select=assemblies.active, describe=assemblies.describe,
        filename={"type": "string"}, disk_revision={"type": "string"}, revision={"type": "string"},
    )

    def open_drawing(args):
        if set(args) != {"filename"}:
            raise ToolError("Provide the drawing filename.")

        def on_main_thread():
            _require_idle(window)
            return drawings.open_file(window, args["filename"], host=host)

        return dispatch(on_main_thread)

    def save_drawing(doc, filename, revision):
        result = drawings.save_new(window, doc, filename, revision)
        window._drop_autosave(doc)
        return result

    server.register_tool(Tool(
        "drawing/open", "Open a drawing with a linked Part Studio in the bridge directory.",
        _schema(filename={"type": "string"}), open_drawing,
    ))
    _register_document_tool(
        server, window, dispatch, "drawing/save_new",
        "Save an untitled drawing to a new file in the bridge directory.",
        save_drawing, select=drawings.active, describe=drawings.describe,
        filename={"type": "string"}, revision={"type": "string"},
    )

    def open_studio(args):
        if set(args) != {"filename"}:
            raise ToolError("Provide the Part Studio filename.")

        def on_main_thread():
            _require_idle(window)
            studios.open_file(window, args["filename"], host=host)
            return _inspect(window)

        return dispatch(on_main_thread)

    def derive(doc, filename, part_id, configuration):
        params = studios.derive_parameters(window, doc, filename, part_id, configuration)
        return {"feature_id": _add_feature(doc, "derived", **params)}

    server.register_tool(Tool(
        "document/open_studio", "Open a Part Studio file in the bridge directory.",
        _schema(filename={"type": "string"}), open_studio,
    ))
    _register_document_tool(
        server, window, dispatch, "configuration/set_table",
        "Replace the Part Studio configuration table and select its active configuration.",
        lambda doc, **args: studios.set_table(window, doc, **args), describe=_inspect, active={"type": "string"},
        rows={"type": "array", "minItems": 1, "maxItems": 32,
              "items": {"type": "object", "required": ["name"], "additionalProperties": False,
                        "properties": {"name": {"type": "string"},
                                       "vars": {"type": "object", "additionalProperties": {"type": "string"}},
                                       "suppress": {"type": "array", "items": {"type": "string"}}}}},
    )
    _register_document_tool(
        server, window, dispatch, "configuration/activate",
        "Switch the Part Studio to an existing configuration.",
        studios.activate, describe=_inspect, name={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "feature/derive_part",
        "Link a part from a named configuration of another Part Studio.",
        derive, describe=_inspect, filename={"type": "string"}, part_id={"type": "string"},
        configuration={"type": "string"},
    )

    def list_plugins(args):
        if args:
            raise ToolError("This tool takes no arguments.")
        return dispatch(plugin_features.catalog)

    def add_plugin_feature(doc, feature_type, parameters):
        values = plugin_features.parameters(doc, feature_type, parameters)
        return {"feature_id": _add_feature(doc, feature_type, **values)}

    if not getattr(window, "headless", False):
        server.register_tool(Tool("plugin/list_features", "List features registered by installed plugins.",
                                  _schema(), list_plugins))
        _register_document_tool(
            server, window, dispatch, "plugin/add_feature",
            "Add a feature registered by an installed FreeShape plugin.",
            add_plugin_feature, describe=_inspect, feature_type={"type": "string"}, parameters={"type": "object"},
        )

    def add_fillet(doc, part_id, edge_ids, radius_mm):
        if not _positive_mm(radius_mm):
            raise ToolError("Provide a positive radius in mm.")
        refs = geometry.edge_references(doc, part_id, edge_ids)
        return {"feature_id": _add_feature(doc, "fillet", edges=refs, radius=radius_mm)}

    def add_chamfer(doc, part_id, edge_ids, distance_mm):
        if not _positive_mm(distance_mm):
            raise ToolError("Provide a positive distance in mm.")
        refs = geometry.edge_references(doc, part_id, edge_ids)
        return {"feature_id": _add_feature(doc, "chamfer", edges=refs, distance=distance_mm, tangent=False)}

    _register_document_tool(
        server, window, dispatch, "geometry/list_edges",
        "List the solid part's current edges for fillets and chamfers.",
        geometry.list_edges, part_id={"type": "string"},
    )
    edge_ids = {"type": "array", "items": {"type": "string"}, "minItems": 1, "uniqueItems": True}
    _register_document_tool(
        server, window, dispatch, "feature/add_fillet",
        "Apply a constant-radius fillet to edges from the most recent edge listing.",
        add_fillet, describe=_inspect, part_id={"type": "string"}, edge_ids=edge_ids,
        radius_mm={"type": "number", "exclusiveMinimum": 0},
    )
    _register_document_tool(
        server, window, dispatch, "feature/add_chamfer",
        "Apply an equal-distance chamfer to edges from the most recent edge listing.",
        add_chamfer, describe=_inspect, part_id={"type": "string"}, edge_ids=edge_ids,
        distance_mm={"type": "number", "exclusiveMinimum": 0},
    )

    def active_project_document(window):
        if window.doc is None:
            raise ToolError("Open a FreeShape document.")
        return window.doc

    _register_document_tool(
        server, window, dispatch, "document/export_script",
        "Export the active document and its open linked documents as a new Python project script.",
        lambda doc, filename: project_script.export(host.documents() if host else window.docs.values(), doc, filename),
        select=active_project_document, filename={"type": "string"},
    )

    def polygon(doc, plane, points_mm, fixed_vertices, constraints):
        if plane not in ("Top", "Front", "Right"):
            raise ToolError("Choose Top, Front, or Right.")
        sketch = polygons.create(points_mm, fixed_vertices, constraints)
        feature_id = _add_feature(doc, "sketch", plane={"kind": "std", "name": plane}, sketch=sketch.to_dict())
        return {"feature_id": feature_id, **polygons.describe(sketch, doc.state.sketches[feature_id])}

    def set_sketch_angle(doc, sketch_id, constraint_id, angle_degrees):
        if doc.rollback is not None:
            raise ToolError("Restore the end of the feature history before changing the sketch.")
        index = doc.feature_index(sketch_id)
        if index is None or index >= doc.active_count() or sketch_id not in doc.state.sketches:
            raise ToolError("Select an active sketch.")
        feature = deepcopy(doc.features[index])
        sketch = Sketch.from_dict(feature["params"]["sketch"])
        polygons.set_angle(sketch, constraint_id, angle_degrees)
        feature["params"]["sketch"] = sketch.to_dict()
        _replace_checked(doc, index, feature, require_one_region=True)
        return {"sketch": polygons.describe(sketch, doc.state.sketches[sketch_id])}

    _register_document_tool(
        server, window, dispatch, "sketch/add_polygon",
        "Create a closed line profile with optional fixed vertices and geometric constraints. Indices start at zero.",
        polygon, plane={"type": "string", "enum": ["Top", "Front", "Right"]},
        points_mm={"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
        fixed_vertices={"type": "array", "items": {"type": "integer"}},
        constraints={"type": "array", "items": {"type": "object"}},
    )
    _register_document_tool(
        server, window, dispatch, "sketch/set_angle",
        "Change an angle dimension, solve its sketch, and rebuild dependent features.",
        set_sketch_angle, describe=_inspect, sketch_id={"type": "string"},
        constraint_id={"type": "string"}, angle_degrees={"type": "number"},
    )

    _register_document_tool(
        server, window, dispatch, "history/list",
        "List saved and named versions of the active Part Studio.",
        versions.list_versions,
    )
    _register_document_tool(
        server, window, dispatch, "history/create",
        "Create a named version of the active Part Studio.",
        versions.create, name={"type": "string"}, note={"type": "string"},
    )
    _register_document_tool(
        server, window, dispatch, "history/restore",
        "Restore a version of the active Part Studio as an undoable edit.",
        lambda doc, version_id: versions.restore(
            doc, version_id, pinned_configurations=studios.pinned_configurations(window, doc.uid)),
        describe=_inspect, version_id={"type": "string"},
    )
