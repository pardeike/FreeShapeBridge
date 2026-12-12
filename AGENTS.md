# Project checks

Run `./scripts/check` after a code change. It saves full output in
`.logs/check.log` and prints `ok` when tests and packaging pass.

## Workflow coverage

Run the GABS test with `FREESHAPE_TEST_GABS` set to an absolute binary path.
It launches FreeShape through GABS and verifies these workflows over MCP.
Keep its settings and document copies in the test directory.
The same command exercises the headless worker. Verify that modelling does
not load the desktop or Qt widgets. Save, restart, reopen and edit a native
file before exporting. Mock desktop launches in automated tests.

- Part Studio. Constrain and extrude a profile, change its driving angle,
  and verify the solid and edge features rebuild. Check Undo and version restore.
- Assemblies. Insert a linked part, create a mate, turn a hinge, and check
  placement, the bill of materials, and saved links.
- Drawings. Add a view and a dimension. Verify editable DXF entities and reopen
  the drawing against its saved source.
- Sheet metal. Build a flange, check the flat outline and bend line, and verify
  the stock layout.
- Document lifecycle. Save and reopen linked documents. Check configuration
  overrides and suppression, derived parts, and named versions.
- Exchange and extensions. Round-trip STEP, check STL, rebuild exported Python
  projects, and measure geometry built by a registered plugin feature.
