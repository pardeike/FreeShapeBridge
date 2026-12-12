# Autonomous CAD checks

The baseline uses FreeShapeBridge `fdbc7a5307912e293802c7f1294bca8a9f681402`,
FreeShape 2.7.0 `dfa6ff88e3ff24eb82bc81364c92de28992dbc27`,
lib-gab-python `ce72c9533e2e6ec8fa9f7a6a8d7cea8ae6486d3a` and
the local GABS 1.1.3 binary `64ae31643dfe42e7a83bec595c951965e51a3fd6`.
The bridge supports FreeShape 2.6 through 3.2. Tab management requires 2.7 or later.
The managed tests ran on macOS with 2.6.0, 2.7.0, 2.8.0, 2.8.1, 2.9.0,
3.0.0, 3.1.0 and 3.2.0. This verifies the bridge workflows on those releases.
See the [tool guide](guide.md) for the operations available to agents.

| Baseline | Gap and approach | Test coverage |
| --- | --- | --- |
| Studio inspection reports volume per part | Measure solids, bounds, mass properties and validity separately | Analytic block and compound |
| Feature preview ends at insertion | Check a scratch document through the last active feature before a native edit | Wrong volume, downstream error, one undo |
| Tab handles, assembly and file revisions | Guard studio edits and selections against stale state | Change tab, undo, switch configuration |
| Configuration table rebuilds | Try simultaneous overrides without touching the live table | Reordered sweep, failed expression, cancellation |
| Edge listing and sketch creation | Filter topology and inspect sketch constraints and dependencies | Four holes, moved axis, open sketch |
| Assembly poses and mates | Check transformed pairs and sampled hinge angles | Overlap, touch, clearance, rotation |
| Full inspection and individual edits | Select fields and preflight bounded batches | Wire size, invalid final step, committed prefix |
| GABS already provides tool names and detail | Document discovery and measure the separate core and bridge lists | Managed MCP run |
| STEP and STL export | Render selected geometry to a new workspace PNG | Check dimensions and unchanged UI state |
| Managed launch test | Measure timings and recover a lost edit response | Repeat the same model and compare medians |

[SolidCraft reference](https://github.com/tangency-labs/solidcraft/tree/4762b46440cf4ed3630e73d122640398e0ecdb60/crates/mcp/src)
uses separate expectation evaluation, delta capture, compact output and batch preflight in
`tools.rs`. Its tests distinguish native atomic execution from document checkpoint recovery.
FreeShape's `Document.preview` stops at the inserted feature. Its `compute` updates
the document cache. A preview alone cannot verify downstream features.

The [SolidCraft tests](https://github.com/tangency-labs/solidcraft/blob/4762b46440cf4ed3630e73d122640398e0ecdb60/crates/mcp/src/tests.rs)
cover trial restoration, filtered summaries and refused batches. Its
[interference tests](https://github.com/tangency-labs/solidcraft/blob/4762b46440cf4ed3630e73d122640398e0ecdb60/crates/engine/src/cmd/interference_tests.rs)
exercise placed geometry. FreeShapeBridge uses native scratch studios for
trials and reports partial batch completion. It has no SolidCraft dependency.

FreeShape 2.6.0 `b3f41bfc5911a5e26f961f92bcbf6e7056a5c736` and
[the fork](https://github.com/pardeike/FreeShape/tree/18765596a62c5fb6d1f42921c84f7a0ac34a5bf6)
have identical FreeShape Python sources. The document, feature, kernel and
assembly modules also match 2.7. The newer UI and plugin host enable tab
management. Both versions ran the managed MCP test on macOS with Python 3.13.
The 2.6 run omits host lifecycle and tab-specific checks. Windows CI covers
the frozen application separately.

## Measured cost

The [managed client](../tests/test_gabs.py) used the same Mac, FreeShape 2.7,
GABS and lib-gab for both builds. Each run started a new empty studio,
created a 40 × 20 mm rectangle, extruded it to 10 mm and changed depth to 12 mm.
The baseline read the final volume from the depth response. The checked
workflow requested a compact inspection and one three-step batch with
`expect={"volume_mm3":9600}` on the last step. Both verified 9,600 mm³.

| Median per model | Baseline | Checked |
| --- | ---: | ---: |
| MCP calls after studio creation | 3 | 2 |
| Request bytes | 644 | 691 |
| Response bytes | 2,240 | 2,103 |
| Elapsed time in calls | 25.66 ms | 20.74 ms |
| Native Document.rebuild calls | 3 | 9 |
| Failures / retries on this path | 0 / 0 | 0 / 0 |
| Separate games_start time | 1,397.66 ms | 1,272.50 ms |

Each build ran three launches with three fresh models per launch.
Times exclude discovery and studio creation. Wire bytes include JSON-RPC
and line endings. A separate instrumented run counted three live rebuilds
per model and six additional scratch rebuilds for checked edits. These
counts exclude preview computations. Larger models may spend more time
in rebuilds than they save on calls. Startup varied between runs.

With compact UTF-8 JSON, the MCP `tools/list` result stayed at 13 tools
and 8,570 bytes. The complete `games_tool_names` result with `limit=200`
grew from 56 tools and 2,339 bytes to 66 tools and 2,719 bytes.

## What the tests prove

- [Manufacturing workflows](../tests/manufacturing_workflow.py) exercise
  frame joints, cut lists, sketch patterns, a nut pocket, an M6 thread,
  STL import and a saved view through GABS. A 40 × 10 × 10 mm steel bar
  checks axial displacement under 100 N and the steady temperature rise
  under 1 W against analytical values. These checks cover simple load
  cases and do not establish accuracy on arbitrary meshes.

- [Three headless designs](../tests/profile_designs.py) use GABS to save
  native studios, restart the worker and edit one variable per file.
  A housing grows from 80 to 84 mm with 0.30 mm clearance on each side.
  A mounting bore grows from Ø3.2 to Ø4 mm while the cable channel stays put.
  A lofted case grows from 28 to 30 mm above a fixed 14 mm seam.
  The tests reimport STEP solids and check STL mesh edges and volume for
  both versions. They exercise explicit tool calls. They do not score
  how often an AI model chooses the right calls from a prompt.

- [Managed MCP](../tests/test_gabs.py) rejects 9,500 mm³ with the measured
  9,600 mm³ and unchanged revision. One corrected request commits the change.
  One undo restores 8,000 mm³. Four Ø4 holes then leave 8,000 − 160π mm³.
  The test checks their axes and probes each passage. Separate STEP and STL
  checks compare bounds and volume, then verify oriented mesh edges.
- [Studio tests](../tests/test_verification.py) move a hole without changing
  the volume. They also cover cancellation, exceptions, stale IDs, cache
  isolation, failed live measurements and partial batches.
- [Assembly tests](../tests/test_assemblies.py) measure repeated instances,
  rotation and sampled hinges. [The enclosure](../tests/test_enclosure.py)
  uses three linked native studios. Four bosses overlap the lid by 8π mm³.
  One variable change leaves 0.25 mm clearance. After saving and reloading,
  a native parameter edit reduces the gap to 0.10 mm, below the 0.20 mm target.
  The test uses FreeShape's document API for this edit. It does not drive a GUI.
  The 2.7 managed MCP test also opens the saved assembly in FreeShape,
  recreates the collision and corrects it through the linked studio.
  Both intended rim contacts remain intact.
