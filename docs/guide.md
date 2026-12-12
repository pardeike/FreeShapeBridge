# FreeShapeBridge reference

[Back to quick start](../README.md)

## Install with Python

Use this route if you run FreeShape from Python, including on macOS or Linux.
If FreeShape and lib-gab are already installed in your environment, download
the `.whl` file from the [latest release](https://github.com/pardeike/FreeShapeBridge/releases/latest).
Run these commands in the download folder to install the wheel and locate the plugin.

```sh
python -m pip install freeshape_bridge-1.0.0-py3-none-any.whl
python -c "from pathlib import Path; import freeshape_bridge as b; print(Path(b.__file__).parent / 'plugin/freeshape_gabs.py')"
```

For a source installation, clone [FreeShape](https://github.com/richiewillmott/FreeShape),
[lib-gab-python](https://github.com/pardeike/lib-gab-python), and
[FreeShapeBridge](https://github.com/pardeike/FreeShapeBridge) into sibling
directories. Check out a supported FreeShape release. From FreeShapeBridge,
run this command in the Python environment you want GABS to use.

```sh
python -m pip install -e ../FreeShape -e ../lib-gab-python -e .
```

In FreeShape, open **Document > Plugins > Manage plugins**. Install
the plugin from the path printed above. For a source installation, use
`src/freeshape_bridge/plugin/freeshape_gabs.py`.

Add a FreeShape entry under `games` in your GABS configuration. Set
`target` to the Python executable from the environment where you installed
FreeShape and the bridge. Use an existing absolute directory for project files.

```json
"freeshape": {
  "id": "freeshape",
  "name": "FreeShape",
  "launchMode": "DirectPath",
  "target": "/path/to/venv/bin/python",
  "args": ["-I", "-mfreeshape"],
  "env": {
    "FREESHAPE_GABS_AUTOSTART": "1",
    "FREESHAPE_BRIDGE_DIRECTORY": "/path/to/projects"
  }
}
```

Python's `-I` mode keeps the working directory and `PYTHONPATH` out of the
module search path. Install the packages into the selected environment.
Keep the bridge workspace separate from the app and plugin directories.

## Model without a desktop window

Install the Python packages above. The headless worker runs FreeShape's
document model directly. It needs no running FreeShape app, display server,
Qt application or installed desktop plugin. The portable Windows plugin alone
cannot start this worker.

Add this second entry under `games` to keep both launch modes. Replace the
two paths with your own. The workspace must exist before launch.

```json
"freeshape-headless": {
  "id": "freeshape-headless",
  "name": "FreeShape Headless",
  "launchMode": "DirectPath",
  "target": "/path/to/venv/bin/python",
  "args": ["-I", "-m", "freeshape_bridge.headless"],
  "env": {
    "FREESHAPE_BRIDGE_DIRECTORY": "/path/to/projects"
  }
}
```

Ask your agent to try a complete round trip.

> Start freeshape-headless through GABS. Build a 40 × 20 mm spacer driven by
> a height variable of 10 mm. Check its volume and save it as spacer.fshape.
> Stop the worker and start it again. Reopen spacer.fshape and change the
> existing height variable to 12 mm. Verify 9,600 mm³, save the change and
> export spacer.step and spacer.stl. Keep the desktop closed.

Use `games_tool_names` with the selected game ID. For this entry the prefix
is `freeshape-headless_`. Call `freeshape-headless_session_status` to check
the mode and versions. The initial document is an empty Part Studio.
The worker owns its documents until it stops. Save each one explicitly.

For an app that resumes a conversation, keep the workspace filename,
document ID and driving feature IDs. On restart, call `document/open_studio`,
check the returned ID and use the fresh revision for edits. Handles, revision
tokens and operation receipts expire with the process. Use `document/backing_file`
and `document/save` to update the existing file. Give exports new filenames.

Use `geometry/preview` for PNGs without opening a window. To show the finished
model on the same computer, save it and its linked studios. Call
`freeshape-headless_document_present` with the active `document_id` on a
machine with a desktop. The result gives the launched process ID and filename.
It does not confirm that the window finished opening. FreeShape opens the file
in a separate process that can stay open after the worker stops. Changes do
not sync between the processes. Avoid editing the same file in both.

The worker supports native studios, linked assemblies and Part Studio drawings.
Use desktop FreeShape for nested assemblies and third-party plugin features.
The worker skips desktop settings, startup plugins and autosave.

## Tool discovery and basic edits

Use `games_start` and then `games_tool_names` with `gameId: "freeshape"`
to discover the bridge. To start it manually in a FreeShape process launched by
GABS, choose **Document > Plugins > Start GABS bridge**, then connect through
GABS. Use **Stop GABS bridge** to close the endpoint.

Call `document/inspect` to get the document and feature IDs. Pass those IDs
and `depth_mm` to `feature/set_extrusion_depth` to edit a fixed depth. For a
variable-driven extrusion, create a variable with `feature/add_variable`,
then pass an expression such as `#depth` to `feature/add_extrusion`. Change
the variable with `feature/set_variable` to rebuild the dependent geometry.
`document/undo` undoes the latest edit in the active Part Studio, including
edits made in the desktop UI.

## Verify a design through GABS

Ask `games_tool_names` for up to 200 names or follow `nextCursor`. Use
`games_tool_detail` with `tool="freeshape_document_apply"` for its schema.
GABS exposes `document/apply` as `freeshape_document_apply`. Inside a checked
request, keep slash names for operations.

### Build, try three depths and export

This example uses the Python `tool(name, **arguments)` helper in
[the managed test](../tests/test_gabs.py). It calls MCP and decodes the result.
Start FreeShape 2.7 or later through GABS with a writable bridge directory and unused filenames.
On 2.6, start with an empty studio and omit `freeshape_document_new` and `freeshape_document_save_new`.

```python
from math import isclose

tool("freeshape_document_new", kind="studio", name="Spacer")
view = tool("freeshape_document_inspect", compact=True)
doc = view["document_id"]
built = tool("freeshape_document_batch", document_id=doc, if_revision=view["revision"], steps=[
    dict(operation="feature/add_variable", args=dict(name="height", expression="10 mm")),
    dict(operation="sketch/add_rectangle", args=dict(plane="Top", width_mm=40, height_mm=20)),
    dict(operation="feature/add_extrusion", args=dict(sketch_id={"from_step": 1}, depth="#height"),
         expect=dict(solid_count=1, volume_mm3=8000)),
])
height = built["steps"][0]["feature_id"]
measured = tool("freeshape_geometry_measure", document_id=doc, metrics=["area_mm2"])
part, = measured["parts"]
assert isclose(part["area_mm2"], 2800, abs_tol=.001)
pid = part["part_id"]
trial = tool("freeshape_configuration_probe", document_id=doc, if_revision=built["revision"],
             cases=[dict(name=str(d), overrides={height: f"{d} mm"}, expect=dict(volume_mm3=800*d))
                    for d in (8, 10, 12)])
assert trial["all_passed"]
edit = tool("freeshape_document_apply", document_id=doc, if_revision=trial["revision"],
            operation="feature/set_variable", args=dict(feature_id=height, expression="12 mm"),
            delta=True, expect=dict(volume_change_mm3=1600, parts=[
                dict(part_id=pid, extent_mm=[40, 20, 12], volume_mm3=9600, valid=True, closed=True)]))
assert edit["mutation"] == "committed"
tool("freeshape_exchange_export_part", document_id=doc, part_id=pid, filename="spacer.step")
tool("freeshape_document_save_new", document_id=doc, filename="spacer.fshape")
```

The trial volumes are 6,400, 8,000 and 9,600 mm³. Only the final edit changes
the height. To edit a fixed depth instead, use `feature/set_extrusion_depth`
with the extrusion's `feature_id` and `depth_mm`.

### Measure and compare

- `freeshape_document_inspect` accepts `compact=true` or `fields` from its schema.
  Both return feature and part IDs, errors, warnings and the current revision.
  Reinspect after a rebuild, undo, configuration change or tab replacement.
  Keep file revisions and assembly revisions separate.
- `freeshape_geometry_measure` totals the specified `part_ids`, or the whole studio
  if omitted. It sums volumes even when parts overlap. A compound can contain
  several solids. Sheet metal uses its folded solid. A surface without solids
  or a nonpositive volume fails measurement.
- Every part includes `solid_count`, `volume_mm3`, `min_mm`, `max_mm` and `extent_mm`.
  Bounds follow studio axes without added shape tolerance. Optional `metrics`
  include `area_mm2`, uniform-density `center_mm`, `face_count`, `edge_count`,
  shell closure (`closed`) and kernel validity (`valid`). None certifies printability.
- Use `expect` for studio counts, volume, signed `volume_change_mm3`, `no_new_errors`
  or a list of part checks under `parts`. Each part check needs a `part_id`.
  Counts, IDs and flags match exactly. Area and volume accept a number or
  inclusive bounds such as `{"min":7999,"max":8001}`.
- For each scalar, range endpoint or vector component, the allowed error is
  `max(absolute, relative * abs(expected))`. The defaults for `expect.tolerance`
  are `length_mm=0.001`, `area_mm2=0.001`, `volume_mm3=0.01` and `relative=0.000001`.
  These are comparison thresholds. Kernel integration accuracy depends on the surface.
- `freeshape_document_apply` checks the active rebuild in a scratch studio.
  It rejects new feature errors even without expectations. Set `compact=true`
  to omit measurements, or request `fields` from `measurements`, `features` and `parts`.
  Set `delta=true` for added and removed IDs, signed measurement changes and error changes.
  A moved hole can leave every reported scalar unchanged. Only `mutation="unchanged"`
  means the edit required no native change.
- `freeshape_configuration_probe` takes 1–16 named cases with 1–32 simultaneous
  variable overrides each. Optional fields are `configuration`, `metrics` and `expect`.
  Each case compares against its own configuration before overrides. Check
  `passed`, `errors`, `failures` and any `reason`. Existing errors can survive a passing case.
  Probes and checked edits exclude studios with derived parts or plugin features.

### Recover from a failed edit

The checked operations cover rectangles, circles, variables, extrusions, scoped
cuts and additions, through-holes and fixed depth changes. A batch accepts 1–8
steps. Use a zero-based `{"from_step":0}` for a compatible earlier sketch,
extrusion or variable ID. A malformed step fails preflight before any edit.
Each successful change creates one native undo step. There is no automatic rollback.

A wrong volume returns an MCP tool error. Decode the JSON after ` | ` with
`json.JSONDecoder().raw_decode`. This excerpt shows the key fields.

```json
{"code":"EXPECTATION_FAILED","mutation":"rejected","predicate":"volume_mm3",
 "expected":9500,"actual":9600,"units":"mm3","tolerance":0.01}
```

- For `STALE_REVISION`, inspect the active studio and confirm the target again.
  For `REBUILD_FAILED`, inspect the affected features. For `MEASUREMENT_FAILED`,
  check `mutation` before retrying. A live measurement can fail after commit.
- A rejected step made no change. On `committed` or `unknown`, measure the live state.
  For batches, read `failed_step`, `committed`, `skipped` and `revision`.
  Resume only the missing steps with current IDs. Empty delta entries are omitted.
- Give each attempt a unique `operation_id`. If a response goes missing, call
  `freeshape_document_outcome` with that ID. A timeout does not cancel running work.
  The last 32 named attempts in this session replay their original outcome,
  including rejections. For `UNKNOWN`, inspect before retrying. Use a fresh ID
  for a corrected attempt. Time limits apply between cases or steps. A kernel
  call can run beyond five seconds.

### Check the actual geometry

Call `freeshape_geometry_topology` with `document_id`, `part_id` and these filters
to find Ø4 mm cylinders parallel to Z.

```json
{"kind":"faces","surface":"cylinder","parallel":[0,0,1],"radius_mm":2,"tolerance_mm":0.01}
```

Follow `cursor` while `truncated` is true. Keep the revision and filters unchanged.
Pages contain at most 100 results. Planar normals follow face orientation.
`reversed` is relative to the underlying surface. Cylinders report the surface
axis and axis point. Split faces have separate IDs. For edges use `kind="edges"`
and optionally `length_mm`. Pick explicit IDs from the latest selection.
After a stale selection, compare the candidate descriptors and query again.

For each expected hole, call `freeshape_geometry_passage` with the same IDs,
`start_mm=[6,6,-1]`, `end_mm=[6,6,11]` and `radius_mm=1.99` for a 10 mm block.
`clear` means the probe found no solid obstruction. `through_verified` also
requires a full inward cylindrical wall on that axis and a probe spanning
the part. Split or interrupted walls can give inconclusive results.
Use `freeshape_sketch_inspect` with `document_id` and `sketch_id` for constraints,
degrees of freedom, region areas, expressions and dependent features.

Use `freeshape_assembly_clearance` with `document_id`, assembly `revision`,
`instance_ids` and `clearance_mm`. Set `against_rest=true` to include unselected
instances. Use `exclude` for pairs that intentionally touch. The default length
tolerance is 0.0001 mm. Results distinguish overlap, contact, insufficient gap,
clear and indeterminate pairs. Distant pairs can report only `gap_lower_bound_mm`.
Check `truncated` at the 64-pair limit. A revolute `mate_id` and up to 12 relative
`angles_degrees` sample isolated positions, with at most 128 pair checks in total.
Samples establish clearance only at those poses.

For a visual check, call `freeshape_geometry_preview` with `document_id`,
`part_ids`, `view` and a new PNG `filename` in the workspace. The 512 × 512
preview supports front, right, top and isometric views, up to 16 parts and
30,000 triangles. Colours distinguish parts in selection order. They do not
represent saved finishes. The preview leaves the desktop camera and selection alone.

For local profiling, set `FREESHAPE_BRIDGE_TIMINGS` to a writable log path.
Each checked request logs dispatch, computation, measurement and serialization
times, the operation, code, requested step count and encoded payload bytes.
This excludes MCP framing. See [measurements and limitations](capabilities.md).

## Document tabs

FreeShape's plugin host API v2 enables `document/list`, `document/activate`,
and `document/new`. Use the session handle from `document/list` to activate a
tab. A saved document ID can be shared by two copies of a file. A session
handle identifies one open tab and expires when that tab closes. Feature
tools still take the active document's saved ID.

Use `document/new` to create a Part Studio or assembly. Save its first file
with `document/save_new` or `assembly/save_new`. These tools return the disk
revision for subsequent saves and reject an existing filename. Save linked
Part Studios before saving an assembly.

The bridge uses the host lifecycle in FreeShape 2.7 and later. This stops the
listener and disconnects its clients when FreeShape reloads plugins or
closes. FreeShape 2.6 uses the legacy startup path.

## Editable profiles and lofts

Use `freeshape_feature_profile_solid` to create a solid, add material or
cut a specific part. Pass the current `document_id`, `if_revision` and a
`profile` like this one. First define a length variable named `rise`.

```json
{
  "plane": "Top",
  "operation": "new",
  "sections": [
    {"offset_mm": 14, "x_mm": 0, "y_mm": 0, "width_mm": 62, "height_mm": 48, "radius_mm": 18},
    {"offset_mm": "14 mm + #rise / 2", "x_mm": 2, "y_mm": 2, "width_mm": 58, "height_mm": 44, "radius_mm": 16},
    {"offset_mm": "14 mm + #rise", "x_mm": 8, "y_mm": 8, "width_mm": 46, "height_mm": 32, "radius_mm": 10}
  ]
}
```

Two to six sections at increasing or decreasing offsets make a loft.
For a loft, use `normal_start` or `normal_end` to leave a section
perpendicular to its plane when the host supports end conditions.
One section needs a positive `depth_mm` and accepts `reverse: true`.
For `add` or `remove`, include the target `part_id` inside the profile.
A missed extrusion cut fails before FreeShape can try the other direction.
Use a measurement after subsequent variable changes. FreeShape rebuilds
those edits with its native rules.

Top uses XY and offsets toward +Z. Front uses XZ and offsets toward −Y.
Right uses YZ and offsets toward +X. The coordinates locate the lower
left of a rectangle or the centre of a circle. For a circle, replace
width, height and radius with `diameter_mm`. Use `radius_mm: 0` for square
corners. Coordinates and corner radii are numbers. Other lengths accept
FreeShape expressions. One Undo removes the entire operation.

To check a fit, call `freeshape_geometry_section` with `document_id`,
one or two `part_ids`, `plane` and `offset_mm`. Inspect the line endpoints
and circular centres in studio coordinates. Two parts also return
`outline_gap_mm`, the minimum distance between their outlines in this
slice. Nested outlines can enclose overlapping material. Check which
side contains material before interpreting this as clearance.

## Manufacturing and simulation

Discover tools on the running host through GABS. FreeShape 3.2 supports the
workflows below. Older releases expose the operations they support.
Use the active studio's `document_id` for each call.

### Frames

> Draw a 400 × 300 mm rectangle on the Front plane. Build a frame along it
> from 40 × 40 × 3 mm square hollow sections with mitred corners.
> Show me the cut list and an isometric preview.

Use `frame/catalog` to find families and sizes. Pass the rectangle's sketch ID,
`family: "shs"`, `size: "40x40x3"` and `corner: "miter"` to `frame/create`.
For an open path, use `sketch/path` with a plane and an ordered list of
2D points in mm. The path uses fixed points. Each segment defines a member
centreline. Check the actual stock lengths with `frame/cut_list`.

Use `frame/trim` to cut one group against another. Get fresh IDs from
`geometry/topology` after each edit. Select an inside corner edge for
`frame/gusset` or a planar end face for `frame/end_cap`.

### Patterns and fasteners

Start with a sketch containing the seed geometry. Both `sketch/linear_pattern`
and `sketch/circular_pattern` repeat all supported nonconstruction curves.
The count includes the seed. Supply a step vector in mm for a row or a centre
and optional sweep angle for a circle. To change the count later, get the
pattern ID from `sketch/inspect` and call `sketch/resize_pattern`.

Use `feature/fastener_holes` on a target part with sketch points or circle
centres. Choose the ISO clearance size, fit and head recess. A hex or square
nut pocket goes on the opposite side. A pocket clearance of 0.15 mm adds
0.30 mm across the flats and 0.15 mm to the depth.

For a modelled thread, use `geometry/topology` to find the cylindrical face
of a shaft or tap drill bore. Pass its face ID, part ID and ISO size to
`feature/thread`. The available options include handedness and length.
On hosts with thread presets, you can also set fit, lead-in and starts.

### Stress and heat

Select disjoint sets of fixed and loaded faces from `geometry/topology`.
Choose a material from the tool schema. Both tools analyse one valid solid
in a separate FreeShape solver process. The result includes the source
revision. If it differs from the active revision, refresh the face IDs
and repeat the analysis.

- `simulation/stress` applies a total force vector in newtons across the
  loaded faces. It reports maximum displacement in mm, maximum von Mises
  stress in MPa and a safety factor. The linear isotropic model cannot
  account for weaker bonds between print layers.
- `simulation/heat` applies total power in watts to the loaded faces.
  Fixed faces stay at the specified temperature in °C. All other faces
  are insulated. The result includes minimum, maximum and mean heated
  face temperatures.

The solver uses FreeShape's default mesh unless you give `mesh_size_mm`.
A run times out after 60 seconds. Compare results at different mesh sizes
before drawing conclusions about local peaks.

### Imported meshes and views

Use `exchange/import_stl` with an STL filename in the bridge directory.
Check each body's solid count. A mesh with missing triangles can produce
a surface. Imported geometry retains its facets and has no sketch history.

Use `view/save` with a new name and a direction from the model toward the
viewer. Save the document to keep the view. List names with `view/list`.
For `geometry/preview`, set `view` to `named:Oblique` for a view named
Oblique. The preview fits the selected parts to the image and uses the
saved orientation with orthographic projection.

## Circles and cuts

Use `sketch/add_circle` with a centre and diameter. Use
`feature/extrude_into_part` to add or remove a sketch region on one part.
The operation rejects a miss or a change that removes the target part.
Use `feature/add_through_hole` to drill a single solid at the points or
circle centres of an active sketch.

## Polygon sketches

Use `sketch/add_polygon` for one closed side profile on Top, Front, or Right.
Vertex and edge indices start at zero. Edge `i` runs from vertex `i` to the
next vertex. Fix selected vertices and add length, angle, parallel, or equal
constraints. Angles are measured between the directed edges in degrees.
Use `sketch/set_angle` with the returned constraint ID. FreeShape solves the
sketch and checks the downstream rebuild before committing the edit.

## Solid edges

Use `geometry/list_edges` to select edges on a single solid. It returns
coordinates, lengths, and corner type where FreeShape can determine it.
Pass edge IDs from the latest listing for that Part Studio to
`feature/add_fillet` or `feature/add_chamfer`. List the edges again after a
geometry change. After creation, the features use FreeShape's native
geometric matching when the model rebuilds.

## Configurations and derived parts

Use `document/open_studio` to open or switch to a saved Part Studio in the
bridge directory. `configuration/set_table` replaces the named rows and
checks each configuration for rebuild errors. Rows can override variable
expressions or suppress features. `configuration/activate` switches rows
as an undoable edit.

`feature/derive_part` links one part from a named configuration of another
Part Studio. The link stays on that configuration when the source tab
switches rows. Save both studios to keep the link and its geometry fallback
on disk.

## Version history

Use `history/create` to name the current Part Studio version and
`history/list` to find a version ID. `history/restore` checks that the
version rebuilds before applying it as an undoable edit. If the current
model differs from the latest version, the bridge records it before
restoring.

## Save and exchange files

Set `FREESHAPE_BRIDGE_DIRECTORY` to an existing absolute directory in the
GABS launch environment. File tools use filenames in that directory.

- Save a Part Studio to its existing backing file with `document/save`.
  Pass the filename and disk revision from `document/backing_file`. If the
  file changed, check it before trying again. For a new document, use
  `document/save_new` on FreeShape 2.7 or later. You can also use Save As in FreeShape.
- Export a part by ID with `exchange/export_part`. Choose a new `.step`,
  `.stp`, or `.stl` filename. Export publication requires a filesystem
  that supports hard links.
- Import a STEP file with `exchange/import_step`. It adds an import feature
  to the active Part Studio, which can be undone.

## Assemblies

Use `assembly/open` to open a saved assembly in the bridge directory. Keep
the linked Part Studio files in the same directory. `assembly/inspect`
returns instance IDs, poses, mates, remaining degrees of freedom, and
the bill of materials.

Use the latest assembly revision for each edit. `assembly/insert_part`
inserts a linked Part Studio part. `assembly/fasten_origins` aligns
an unmated instance to a fixed base using their local origins and axes.
`assembly/turn_revolute_isolated` turns one hinge by a relative angle. It
moves the free side as a rigid group so other hinge angles stay fixed. The
selected hinge must separate the assembly into two groups without another
mate path between them. Isolated turns require a solved assembly without
relations, patterns, or subassemblies. Use `assembly/turn_revolute` to let
the solver move other joints when the mechanism needs coupled motion.
`assembly/slide_isolated` applies the same group motion to a slider. Pass
a signed distance in millimetres along the mate's axis. The command moves
the CAD assembly and leaves physical travel limits to the caller.
`assembly/undo` uses FreeShape's assembly undo history. For an existing
assembly, pass the current assembly revision and the values from
`assembly/backing_file` to `assembly/save`. Save the linked Part Studios first.

## Drawings

Use `drawing/create` with a saved Part Studio filename and a part ID.
`drawing/add_base_view` places a Front, Top, or Right view on the sheet.
`drawing/dimension_span` adds a dimension between the extreme vertices of
a base view in the chosen direction. Use the latest drawing revision for
each operation.

`drawing/export_dxf` writes a new DXF with exact view geometry and editable
dimensions. It refuses missing model geometry and lost dimension endpoints.
Save the linked Part Studio before using `drawing/save_new` to write a
new `.fdwg`. Use `drawing/open` to open the saved drawing.

## Sheet metal

Use `sheet/add_base` with a sketch that has one closed region. Specify
thickness, bend radius, and K-factor. `sheet/list_edges` returns IDs and
coordinates for straight panel edges. Pass a current edge ID to
`sheet/add_flange` with a flange length and angle.

`sheet/export_flat` writes the cut outline and bend lines to a new DXF.
`sheet/nest` places copies of one connected flat pattern on rectangular
stock using FreeShape's bounding-box nesting. Specify the stock size,
spacing, and margin. The DXF includes stock outlines, cuts, and bends.

## Plugin features

`plugin/list_features` describes features that FreeShape has already loaded.
Use `plugin/add_feature` with a feature type and a parameter object. Supply
declared scalar values, numeric expressions, or current part IDs in a part
selection field. Other selection types are listed for discovery and require
the FreeShape UI. Boolean features create new geometry by default. Pass
`op` explicitly to add, remove, or intersect.

FreeShape runs plugin code during rebuilds. Install plugins you trust in
FreeShape before exposing the session through GABS.

## Python project export

`document/export_script` writes a new Python file for the active document
and the project documents linked to it among the open tabs. Open the
linked Part Studios before exporting an assembly or drawing. Use a new
output directory if you run the generated script to write document files.
FreeShape 2.6.0 can omit relative source paths when scripts save linked files.
The bridge can open those assemblies and Part Studio drawings when exactly
one saved Part Studio in the bridge directory has the referenced ID.
The [upstream fix](https://github.com/richiewillmott/FreeShape/pull/63) adds
relative paths when FreeShape writes those files.

## Development

Add tools in `src/freeshape_bridge/tools.py`. Dispatch all document access
on the owning thread. The desktop uses Qt dispatch. The headless worker uses a single request queue. Run `./scripts/check` with uv and the sibling
checkouts to test and build the plugin.

Set `FREESHAPE_TEST_GABS` to the absolute path of a GABS binary before
running `./scripts/check` to include the managed launch and MCP test.

### Windows CI

Windows CI tests the bridge through a Python venv and inside the portable
executable. Pushes and pull requests use FreeShape 2.7.0 and GABS 1.1.3.
Scheduled and manually dispatched runs test the latest stable releases,
including FreeShape versions outside the bridge's supported install range.
The bundled Python library uses a fixed commit so each run builds and tests
the same library.
The save dialog needs an interactive Windows desktop.
