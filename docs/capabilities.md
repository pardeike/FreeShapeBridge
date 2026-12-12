# Autonomous CAD checks

The baseline uses FreeShapeBridge `fdbc7a5307912e293802c7f1294bca8a9f681402`,
FreeShape 2.7.0 `dfa6ff88e3ff24eb82bc81364c92de28992dbc27`,
lib-gab-python `ce72c9533e2e6ec8fa9f7a6a8d7cea8ae6486d3a` and
the local GABS 1.1.3 binary `64ae31643dfe42e7a83bec595c951965e51a3fd6`.
The bridge declares FreeShape 2.6 and 2.7 support. The tab API needs 2.7.

| Baseline | Gap and approach | Evidence to collect |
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
