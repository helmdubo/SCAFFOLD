# Scaffold

Scaffold is a Blender UV workflow for architectural meshes.

The current implementation focus is **Scaffold Core**: an immutable B-rep-inspired interpretation pipeline for topology-aware structural UV alignment.

## Repository structure

```text
AGENTS.md                  # agent router and operating rules
G0.md                      # canonical architecture contract
Scaffold_G0.md             # G0 entry point and archive reference
docs/context_map.yaml      # machine-readable routing/index
docs/                      # modular architecture, phase, layer and agent-rule docs
scaffold_core/             # core implementation package
```

## Current phase

**G5a — Skeleton Runtime** is active alongside **G4a — Strip and bevel features**.

- Layers 0–3 capture the mesh and derive topology, geometry and relations.
- Layer 4 recognises strips and bevels. Its constraints reach the solve through `FeatureConstraint`.
- The `user_filters` stage runs between Layers 4 and 5 and emits `SeamDirective` records.
- Layer 5 assembles quilts, solves the skeleton and writes UVs through `uv_transfer.py`.

The debug add-on lives in `dev/tools/scaffold_graph_debug/`. The public API
and UI packages remain deferred. See [AGENTS.md](AGENTS.md) for phase boundaries.

## Versioning

Scaffold uses three separate numbering systems:

```text
G0 vX.Y:
  architecture contract version

G1 / G2 / G3 / ...:
  implementation phase names

bl_info.version:
  Blender add-on semantic version
```

Example: `G0 v1.1`, `G1`, and `bl_info.version = (0, 1, 0)` can all be true at the same time.

## G1 segmentation policy

Patch segmentation is seam-only by default.

Patch flood fill is blocked by:

```text
mesh/selection border
non-manifold selected edge
explicit Scaffold boundary mark
Blender UV Seam
```

Blender Sharp is not a default Patch boundary source.

A future optional command may support `make seams by sharps`, but Sharp must not become a hidden default segmentation source.

## G2 geometry policy

Layer 2 stores raw measured geometry facts only:

```text
area
normal
centroid
length
chord direction
vertex position
degenerate geometry diagnostics
```

Layer 2 must not contain semantic roles, alignment classes, world orientation,
feature facts, pin facts or UV solve facts.

## G3 relations policy

Layer 3 derives relations including adjacency, continuation, alignment,
junctions, direction families, traces and rails. Relation contracts remain
frozen under [G0.md](G0.md). `WorldOrientation` remains deferred. The world
vertical is an option of the user-filter stage (DD-55).

## Agent workflow

Agents should read `AGENTS.md` first.

`AGENTS.md` routes tasks to the smallest relevant doc set instead of forcing every agent to read the full architecture every time.

Formula:

```text
AGENTS.md = rules of movement
G0.md = constitution
phase docs = what we are doing now
layer docs = contract of a specific layer
agent_rules = operational guardrails
docs/context_map.yaml = machine-readable index
```

## Core package

The core package is:

```text
scaffold_core/
```

The Blender add-on wrapper may later live separately as:

```text
scaffold/
```

The standalone `scaffold/` wrapper remains deferred.

Recommended Blender add-on metadata:

```python
bl_info = {
    "name": "Scaffold",
    "author": "...",
    "version": (0, 1, 0),
    "blender": (4, 0, 0),
    "category": "UV",
    "description": "Structural UV for architectural meshes",
    "location": "UV Editor > Sidebar > Scaffold",
}
```

`category = "UV"` is intentional because the primary workflow lives in UV space.

## Run tests

From repository root (collects `scaffold_core/tests` and the pure debug-overlay
tests in `dev/tools/scaffold_graph_debug`):

```bash
python -m pytest
```

The first architectural tests to keep green are:

```text
scaffold_core/tests/test_forbidden_imports.py
scaffold_core/tests/test_module_docstrings.py
```

## Important docs

| Need | Read |
|---|---|
| Architecture contract | `G0.md` |
| G5a skeleton runtime and UV writing | [G5a](docs/phases/G5a_skeleton_runtime.md) |
| G4a strip and bevel features | [G4a](docs/phases/G4a_strip_feature.md) |
| G2 geometry facts | docs/phases/G2_geometry_facts.md |
| G3 derived relations | docs/phases/G3_derived_relations.md |
| Segmentation / shell policy | `docs/architecture/segmentation_shell_policy.md` |
| Layer 0 contract | `docs/layers/layer_0_source.md` |
| Layer 1 contract | `docs/layers/layer_1_topology.md` |
| Import boundaries | `docs/agent_rules/import_boundaries.md` |
| Anti-overengineering | `docs/agent_rules/anti_overengineering.md` |
| Bug fix protocol | `docs/agent_rules/minimal_patch_protocol.md` |
