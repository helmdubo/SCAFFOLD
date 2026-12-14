# G5a — Skeleton Runtime (phase contract)

Phase start authorized by the user after artist validation of stage-1
structure (rails/families/junctions/seam verdicts on real meshes).
Layer 4 v0 exists since plan Slice Y: G5a reads it only through
FeatureConstraint (DD-18, DD-26): STRAIGHT_STRIP and, since plan Slice AF,
STRAIGHT_LADDER. The user-filter stage exists since plan Slice AH (G0
DD-55): G5a reads it only through SeamDirective.

For new constraints and seam decisions, apply
[From recognition to UV constraints](../architecture/design_decisions.md#from-recognition-to-uv-constraints).
A recognition threshold alone cannot impose a UV equality or choose a stitch.

## Consumed API (validated by tracer + overlay consumption)

```text
Layer 1 topology, Layer 2 facts (incl. per-vertex angle defect,
LocalFaceFan), Layer 3: ConnectedDirectionFamily v1 (per-use, geodesic),
RunEndpointJunction, ScaffoldNode/PatchAdjacency/ScaffoldJunction,
PatchChainDirectionalEvidence, PatchAxes, ScaffoldRail v1 through the
island cut view (cut_scaffold_rail, plan Slice O).
User-filter stage (pass 3): FilterSnapshot.directives (SeamDirective) only;
never the patch classes or the world vertical.
```

## User-filter stage (pass 3, plan Slice AH, G0 DD-55)

```text
scaffold_core/user_filters/ runs after pass 2 and before Layer 5
(run_pass_3_filters; PipelineContext.filter_snapshot). It is not a layer.
Option: FilterOptions(world_up=None, horizontal_angle_degrees=45.0).
  world_up None: no class, no directive; every output equals a run
  without the stage.
  world_up is a direction in the mesh's own space (Layer 0 reads
  vertex.co). The tools that have Blender turn a world axis into that
  space by the object's matrix; a non-uniform object scale is not handled.
Class of a patch (PatchClassRecord): HORIZONTAL when acos(|n . up|) is at
  most the angle (n: the Layer 2 patch normal), else VERTICAL. A patch
  with no usable normal (a zero normal or area, or face area vectors that
  cancel: Layer 2 area_vector_length at most 1e-3 of the Layer 2 area) is
  VERTICAL with a diagnostic. The stage reads Layers 1-4, no Layer 0 data.
  A bevel strip by mark is HORIZONTAL when a rail neighbour that is not a
  bevel by mark is HORIZONTAL; without rail neighbours (no ladder reading)
  the same rule runs over every adjacent patch that is not a bevel by
  mark; with none, its own normal decides. A bevel junction by mark takes
  the majority class of its strips; a tie is HORIZONTAL. Structural bevel
  candidates are ordinary patches here.
SeamDirective, one per seam between two different patches:
  SPLIT when the two classes differ;
  JOIN when they agree and at least one patch is a bevel by mark;
  no directive otherwise.
```


## Module contract (scaffold_core/layer_5_runtime/)

```text
islands.py   - island assembly: spanning tree of stitch decisions.
  Stitch gate (Level A): would-be-interior vertex set =
  mid-chain seam vertices tested |2pi - angle_sum| <= tolerance;
  chain endpoints excluded while they keep any remaining cut incidence
  (T-junction rule). SEAM_SELF always splits. Non-tree seams stay cut.
  Tree-edge priority (plan Slice P): rigid seams first (a straight hinge
  or a coplanar join between planar, unwarped patches; the same
  predicate, is_rigid_seam, decides what the rigid frame crosses), then
  the other accepted seams; longest first inside each group.
  Overlap gate (plan Slice U): a rigid stitch between two rigid parts
  stays cut when the smaller part, unfolded about the seam, would lie
  over the larger one; a non-rigid seam between two rigid parts stays
  cut; islands.unfold_rotation is the one unfolding for gate and frame.
  Quilts (plan Slice AH, G0 DD-55): an island is a quilt, the patches that
  lie together in UV as one chart. A SPLIT seam is never stitched. A JOIN
  seam is stitched without the angle gate when its patches are in
  different parts; it keeps the overlap gate only between two rigid parts
  over a rigid seam, otherwise it joins and the larger part's frame is
  kept. Tree order: rigid seams, then the other seams (more edges first),
  then the JOIN seams (longer 3D length, PatchAdjacency.shared_length to
  9 significant digits, first), then by id. A STRAIGHT_LADDER patch with a JOIN seam lies in its
  quilt and is not laid by its ladder as an island of its own; a quilt
  without a rigid frame may keep its two rails together (quilt_ladders.py).
  UV cut set (islands.uv_cut_chain_ids; SolveResult.uv_cut_chain_ids and
  uv_cut_source_edge_ids): every Chain with a source edge walked on two
  sides by the patch uses that no accepted decision stitched: seams
  between quilts, seams left cut inside a quilt, every SEAM_SELF Chain and
  every slit seam inside one patch. Mesh borders are cuts anyway and are
  not listed.

skeleton.py  - selection-wide solve:
  nodes = ScaffoldNode UNION RunEndpointJunction (rail atoms);
  one equation per RUN per axis connecting ITS OWN endpoints
  (the spike's chain-endpoint bug is contract-forbidden);
  axes = island-local AXIS_A/AXIS_B projected from families in the
  island's unfolded frame (stitch-tree parallel transport);
  dense least squares per axis and per connected group of equations
  (axis_solve.py, plan Slice Z); in a rigid frame every group is
  anchored to the frame by the mean of its nodes' frame coordinate,
  without a frame only the largest group keeps its coordinates;
  snap and drift (plan Slice S): in the rigid frame a run takes an axis
  only within the planar tolerance angle (~5 degrees), and residuals up
  to 1 mm per metre of the island are drift: of its rigid frame's extent
  (the drift shared with the jog check, plan Slice U); without a frame,
  of the larger of its two axis spans, on both axes (plan Slice AK,
  skeleton._island_drift; before, the span along the solved axis), taken
  once with every signed run (plan Slice AM); in a strip island, of each
  axis' own span;
  signs: every equation takes its run's sign as given (rails, joins,
  corner orientation, frame or strip layout); the solve compares no 3D
  directions (plan Slice AM; before, it turned an equation between the
  same two cross components by the dot product of run directions);
  spread safety: contradictory components -> UNCONSTRAINED, excluded,
  their vertices unpinned; residual reported;
  island rails: Layer 3 cuts each family's ScaffoldRail by the island
  (its runs and stitched hinges) and orders the pieces; the pieces are
  the island lines (plan Slice Q), Layer 5 checks them against the frame
  and never orders a line. In an island without a rigid frame the lines of
  the two sides of a stitched Chain are then joined (plan Slice AK,
  frame_free.join_stitched_lines), and the stitched rail of a marked
  ladder strip the quilt could read is made one line (plan Slice AL,
  skeleton._join_marked_rails: all the joins of an island or none); the
  runs of the rail's Chain on a line the mark made from several lines keep
  their length equations unless they contradict
  (skeleton._solve_axis_yielding, plan Slice AM: while an axis has
  contradictory equations such lines are tried alone shortest first by 3D
  rail length, ties together, then the shortest k together (every group
  alone before any two together); the first set whose yielding removes
  the contradiction or leaves fewer contradictory equations among the
  other runs gives no length equation, and the trial restarts; with n
  groups at most 1 + n^2 solves per axis; IslandSkeleton.unmeasured_run_ids holds the runs of the lines
  that yielded), and after the solve the nodes of a line that yielded are
  stations (frame_free.station_marked_rails).

frame_free.py - the consumer of right corners in islands without a rigid
  frame (plan Slices X, AA, AD; split out of skeleton.py in Slice AF):
  axis bipartition, line orientation by the corner turn law, bridge
  vectors, the diagnostic for lines the corners never reach.
  join_stitched_lines (plan Slice AK, G0 DD-47), run after the rail signs
  and before the bipartition: two signed runs of two different uses of a
  stitched Chain with the same segment_indices are one line; their
  relative factor is o_a * o_b * s_a * s_b (orientation signs of the uses,
  rail signs of the runs) in a union-find with parity. Runs that overlap
  only in part are not joined. A pair that contradicts lines already
  joined keeps the line's orientation, with the diagnostic "stitched
  Chain sides disagree on their line orientation: ... -> one line, it
  keeps the orientation it had". A joined line keeps the id and
  orientation of its longest part (tie: the smallest id) and counts its
  stitched Chain once; a line the cut view built across a seam is counted
  as before. It reads Layer 3 run fields, rail signs and the island's
  stitched Chains only; it walks nothing.
  join_marked_rails (plan Slice AL, G0 DD-47), run after
  join_stitched_lines and before the bipartition: for each stitched use
  of the stitched rail that quilt_ladders.stitched_rail_uses names, the
  signed runs are ordered by their first Chain segment and rotated to the
  run that starts at one of the use's ends (Layer 1 PatchChain start and
  end vertex); a run joins the next when the next starts where it ends,
  that vertex is not a use end, and no RIGHT RunCornerRelation or end of
  a RunBridgedCornerRelation bridge whose runs all lie on the rail's
  Chain (any use of it in the island) sits there. Same union-find with
  parity as join_stitched_lines (_join_lines). One MarkedRail per
  stretch: patch, Chain, line, runs, line count (how many lines the join
  made one), name "<patch> (<first source>..<last source>)". The free
  rail is never named. skeleton._join_marked_rails makes the joins of an
  island together: the bipartition of the joined lines is seeded with the
  lengths before the joins (a joined line counts as its longest part);
  if any line comes out OBLIQUE no join is made and one diagnostic
  "ladder strips in a quilt, stitched rails not made one line: with the
  rails joined the quilt's right corners hold a line on both axes, the
  lines are kept as they were: <patches>" names the strips. marked_lines
  (plan Slice AM): one MarkedLine per (rail Chain, joined line) the mark
  made from several lines, with its soft runs (every run of that Chain on
  that line, on every use of the Chain in the island) and its 3D rail
  length (the summed run lengths of its stretches on the strip's own
  stitched use; the largest such sum over uses), never read from the
  other side of the Chain. marked_line_groups: those lines sorted by
  length, a line within MARKED_LINE_TIE = 1e-9 (relative) of a group's
  shortest line in that group, so ids never choose who yields.
  MarkedYield(fewer, left, others): the effect of a yield at its step
  (fewer: how many fewer contradictory equations the other runs have;
  left: how many remain at that step); a later yield does not refresh it.
  station_marked_rails, after the solve, only for a rail whose line
  yielded: walking a stretch, a node without an along coordinate between
  two laid nodes takes the value between them by 3D length; no
  extrapolation. One diagnostic per stretch, H = "ladder strip in a
  quilt, stitched rail made one line from N lines, L m in 3D": "H, keeps
  its length: <name>"; "H, gives no length equation, its line has no
  signed run on an axis: <name>"; or "H, yields its length: without its
  length equations the other runs of its axis have <effect>" ("H, yields
  its length together with K other line(s) the mark made: without their
  length equations the other runs of its axis have <effect>"), effect "no
  contradictory equation" or "F fewer contradictory equations (M left at
  that step)", followed by ", laid at X m
  (signed difference to L, m): <name>", ", its ends not both laid: <name>" or ", no stations:
  fewer than two of its nodes are laid: <name>".

quilt_ladders.py - a STRAIGHT_LADDER strip inside a quilt (plan Slice AI,
  G0 DD-54), called by skeleton.py after line orientation and by pins.py
  after the stations. Only a frame-free quilt reads it; the ladder chooses
  no axis and no sign, but stitched_rail_uses names the stitched uses of
  the stitched rail of each strip it could read (every run end on the
  ladder, exactly one rail stitched), which frame_free.join_marked_rails
  makes one line before the bipartition (plan Slice AL; its lengths hold
  unless they contradict, plan Slice AM). In a quilt with a rigid frame a strip in the frame
  is unfolded with it, and a strip outside the frame is not laid (a
  diagnostic). A strip is read when exactly one rail is stitched
  in the quilt and the quilt lays that rail in at least one piece (plan
  Slice AK): a signed axis run of the stitched rail holds the profile
  lines between its two ends; a line held on exactly one axis is in a
  piece, a line held on both axes (a plain right corner) or on none is in
  no piece; neighbouring lines share a piece only when one run holds
  both. In a piece its axis is the rail axis, the other the across axis,
  and no free-rail run within the piece may lie on that across axis. Then,
  per piece, the free rail's runs within it on its rail axis lose their
  signs (no length equation; a free-rail run spanning two pieces, a mitre,
  keeps its sign and role); each free-rail vertex of a line in the piece
  takes the rail-axis coordinate of its profile-line partner on the
  stitched rail, and across lies on the line between the free-rail
  vertices of the piece's first and last line, at u from the first line
  over the piece's length; a vertex whose partner has no pin is unpinned
  and counted; a run-end pin is never moved. Lines on no piece are not
  tied; one diagnostic ("ladder strip in a quilt read in pieces, N
  profile lines on no piece -> not tied") counts them. Width: one stitched
  end wholly on the across axis of the piece that holds its line leads the
  free end; with no end stitched both ends take the constraint's width,
  each on its piece's across axis. After the solve a strip read whose
  quilt pins none of its run ends (on both axes) loses its ties and its
  pieces diagnostic. Outcome per strip, exactly one:
  kept together (read in at least one piece), both rails stitched, its
  quilt has a rigid frame (these three are quiet), no rail stitched, its
  stitched rail is not laid on an axis (no piece at all), its free rail
  has a run on the across axis (of the piece it lies in), a run end is
  not on the ladder, it meets the conditions but its quilt pins none of
  its vertices, its patch is outside the quilt's rigid frame, not laid
  (diagnostics).
  It reads the FeatureConstraint, the island's stitched Chains and the
  Layer 1 use-to-Chain mapping only.

axis_solve.py - the per-axis solve: components, equation groups, gauge,
  frame anchoring, residual tolerance and UNCONSTRAINED exclusion. Each
  own-axis run adds its sign times its length, the sign used as given
  (plan Slice AM: no 3D direction is compared; axis_span takes every
  signed run). A run in unmeasured_run_ids (a line the mark made that
  yielded, plan Slices AL, AM) adds no equation and keeps its role, so
  its line still joins its nodes on the cross axis.
  AxisSolve.contradiction_by_run names the run of each contradictory
  equation with its largest residual, before the contradictory
  components are dropped; skeleton._solve_axis_yielding reads it.

pins.py      - output model: vertex -> (uv, pinned flag, island id);
  stations (plan Slice Z): an axis run pins its inner source vertices at
  their arc-length points between its two end pins;
  ladder ties (plan Slice AI): after the stations, each free-rail vertex
  of a strip kept together in its quilt is pinned by its profile-line
  partner (quilt_ladders.tie_free_rails);
  free strip ends (plan Slice AJ): the runs of a STRAIGHT_STRIP's free
  ends (IslandSkeleton.fill_run_ids) get no stations, and their inner
  nodes keep no coordinate: they are left to the fill.
uv_transfer.py - the ONLY bpy write boundary (G5 rule).
  write_pinned_uvs writes UVs+pins in the mesh's current mode without bpy
  operators. It does not call mode_set or unwrap; the artist runs
  Blender's U > Unwrap after the pins are written so the conformal fill
  is owned by Blender UI state.
  write_quilt_uvs (plan Slice AH) acts on the target object only. Before
  changing anything it refuses when the target is not visible, when a
  solved face is hidden (the unwrap skips hidden faces and then lays the
  visible ones differently) or when any other object is in Edit Mode. From
  Object Mode it saves the mesh's selection flags, deselects the other
  objects and enters Edit Mode. It writes the pins
  there, sets the seam flag of every edge of a solved face to "is a UV
  cut" for the duration of the call, selects the solved faces and runs
  Blender's conformal unwrap, so each quilt is one chart. A chart with
  fewer than two distinct pins is then rescaled so that its UV area is
  its 3D area times LAYOUT_UV_PER_MESH_UNIT squared. Finally it restores
  the seam flags, the exact vertex, edge and face selection flags, the
  mode, the object selection and the active object, also when the unwrap
  fails.
```

## Invariants (validation outputs, not hopes)

```text
1. axis-parallel: an axis-classified run's endpoints differ in UV only
   along its own axis (zero violations on flat-grid fixtures);
2. lstsq residual ~0 on developable grids; a residual above the
   island's drift (plan Slice S: 1 mm per metre of span; without a rigid
   frame, since plan Slice AK, of the larger axis span) must be
   accompanied by UNCONSTRAINED diagnostics, never silent smearing. A
   residual within the drift is spread by the solve (a closed outline
   whose mesh lengths miss closure by millimetres);
3. SEAM_SELF sides equal length in UV (band closure invariant);
4. degradation always carries diagnostics naming entities;
5. node/frame agreement (plan Slice N): in an island with a rigid unfolded
   frame, the occurrences unioned into one solve node coincide in that
   frame (node_frame_mismatches is a validation output);
6. rail/line/frame agreement (plan Slice O): every island line with more
   than one run is exactly one island rail segment, and in an island with
   a rigid unfolded frame an ordered island rail runs one way along its
   axis (rail sign times frame sign is constant; rail_frame_conflicts is a
   validation output).
7. pin/frame agreement (plan Slice Z): in an island with a rigid unfolded
   frame every pinned run-end node lies within the island's drift of its
   frame position. No pin comes from an equation group that is not tied
   to a gauge: such a group is anchored to the frame, or unpinned with a
   diagnostic when the island has no frame.
8. stations (plan Slice Z): a station pin lies on the UV segment between
   its run's two end pins at its arc-length fraction and never replaces
   a run-end pin. Exception (plan Slice AI): a free-rail vertex of a
   ladder strip kept together in its quilt is placed by its profile-line
   partner on the stitched rail, not by its own arc length.
9. corner turn (plan Slice AA, G0 DD-51): at every Layer 3 RIGHT corner
   and every bridged right corner (plan Slice AD, G0 DD-52) whose two
   runs (arriving and leaving) have solved ends, the layout turns left at a convex
   corner and right at a reflex one, walking the loop. No island is
   mirrored and no line is flipped against its neighbours.
```

## Non-goals in G5a

Texel scale policy, packing, trim semantics, Layer 4 grammar,
WorldOrientation, curved-chain refinement (OQ-11 remainder), and
ScaffoldTrace/ScaffoldRail construction. The world vertical of the
user-filter stage is not WorldOrientation; Layer 5 never reads it.
Placement and packing of charts are not done: quilts may overlap each
other in UV.

Since plan Slice Q, G5a has no rail order or in-line sign derivation of its
own: lines and the signs of islands without a rigid frame come from the
island rails. Layer 5 must not compensate for a missing or unordered
ScaffoldTrace/ScaffoldRail by adding new rail-order, loop-orientation,
BFS/greedy traversal or sign-propagation heuristics inside Layer 5 (the
relative orientation of whole lines is Layer 5's own, G0 DD-47: it flips
a line as a whole by Layer 3 RIGHT corners, plain or bridged, never one run). If a
fixture needs a direction-stable ordered rail or trace to solve, the correct
G5a behavior is to diagnose/degrade and keep the behavior pinned until the
Layer 3 rail/trace contract exists.

## Implemented status (H3)

```text
Layer 5 v0 is implemented in scaffold_core/layer_5_runtime/.

islands.py:
  spanning-tree island assembly over Level A stitch decisions;
  mid-chain would-be-interior vertices use Layer 2 angle sums;
  stitch endpoints are excluded while remaining cut incidence keeps
  them boundary (T-junction rule);
  SEAM_SELF always splits and non-tree seams stay cut;
  rigid seams enter the tree first (plan Slice P), so a planar patch
  with a path of rigid seams to the frame root joins the frame
  instead of hanging off a warped n-gon;
  the overlap gate (plan Slice U) keeps every rigid island free of
  overlap between its patches.

skeleton.py:
  selection-wide skeleton solve over ScaffoldNode UNION
  RunEndpointJunction atoms;
  one length equation per directional run endpoint pair;
  island lines and rails (plan Slices N, O, Q): the Layer 3 cut view
  keeps only crossings inside one patch or through a hinge stitched in
  the island, so a family that crosses a cut seam splits into several
  lines, and it orders every piece through its stations, so
  a ring opens exactly at the seam the island leaves cut; branches and
  uncut loops stay unordered with diagnostics; IslandSkeleton.rail_segments
  holds the pieces, and the checks of invariant 6 go to
  IslandSkeleton.rail_frame_conflicts (the solve does not use rail order
  yet);
  rigid unfolded frame when no island patch is curved: each patch is
  rotated into the root plane along the stitch tree (rotation about the
  hinge Chain); the frame crosses only straight hinges (the Layer 3
  straight-hinge rule) or joins of coplanar patches (no rotation), warped
  n-gons and patches behind a bent hinge stay outside (OBLIQUE with a
  diagnostic);
  chain ends of a closed rim cut by a SEAM_SELF are matched to their own
  seam side through the face fan of the run's end edge;
  framed runs take AXIS_A / AXIS_B and their orientation sign from the
  unfolded direction (AXIS_A = longest island line, AXIS_B = root normal x
  AXIS_A, so islands are not mirrored); a line whose members disagree
  degrades to OBLIQUE with a diagnostic; a run that leaves its axis by
  more than the island's drift is a jog (plan Slice T): it alone goes
  OBLIQUE and its line keeps its axis;
  an island without a rigid frame bipartitions its lines into axes by the
  right corners of its patch surfaces (Layer 3 RunCornerRelation, plan
  Slice X), takes in-line run signs from its ordered
  island rails (plan Slice Q; a run on an unordered rail stays unsigned
  with a diagnostic and adds no length equation, but keeps its axis role,
  so it still joins its end nodes for the other axis), joins the lines of
  the two sides of a stitched Chain over the same segments (plan Slice
  AK) and orients the
  lines against each other by the turn of Layer 3 RIGHT corners (plan
  Slice AA, G0 DD-51): convex left, reflex right; no 3D directions;
  a right corner turned over one bridge run (Layer 3
  RunBridgedCornerRelation, plan Slice AD, G0 DD-52) links and orients
  the lines of its arriving and leaving runs the same way, and its
  OBLIQUE bridge is laid by one vector equation per axis from the two
  corner turns (IslandSkeleton.bridge_vector_by_run); a line the
  corners never reach stays OBLIQUE with a diagnostic naming it;
  contradictions are excluded as UNCONSTRAINED with diagnostics.

pins.py:
  run_skeleton_solve() orchestrates islands -> skeleton -> pinned UVs;
  pins are keyed by topology vertex occurrence (DD-37), so the two sides of
  a seam keep their own UV (plan Task Card M2); a run end on a seam-cut
  mid-chain vertex touches both seam sides and stays unpinned with a
  diagnostic;
  axis-parallel, SEAM_SELF length, node/frame and rail/line/frame checks
  are validation outputs.

uv_transfer.py:
  writes UV coordinates and pin flags only, and only on faces of the solved
  selection (Slice M1: faces outside it are never touched);
  a loop takes only the pin of its own vertex occurrence in its own patch,
  found through the face corner's Layer 2 face fan; there is no fallback to
  another patch's pin (Task Card M2);
  uses bmesh in Edit Mode and Object Mode (from_edit_mesh / from_mesh);
  write_pinned_uvs calls no bpy operators and performs no automatic
  unwrap; write_quilt_uvs (plan Slice AH) adds mode_set from Object Mode
  and one conformal unwrap with the UV cut set as seams, and restores the
  seam flags and the selection (see the module contract, and
  docs/agent_rules/blender_boundaries.md for what was tested).
```

## Blender workflow

```text
1. Select the target mesh faces, or select one mesh object in Object Mode
   to use all faces of that object.
2. Set the user filter in the Scaffold Graph debug panel if wanted
   (Split vertical from horizontal, Up axis, Angle; on, +Z and 45 by
   default in the panel).
3. Press Write UV (G5a), or Write UV and unwrap quilts.
4. Check the info-bar summary and console diagnostics.
5. After Write UV (G5a) only: in the UV Editor run U > Unwrap to fill the
   fabric between pinned rails. That unwrap uses the mesh's own seams, so
   seams the quilts stitched stay cuts there. Write UV and unwrap quilts
   runs the unwrap itself with each quilt as one chart.
```

Expected currently validated behavior:

```text
- cylinder tube with two seams: rectangular side band, one seam stitched
  inside the island and the other left open;
- extruded_cross: side band plus two separate cap islands;
- l_corridor_tunnel_seamed_folds: one island through the folds;
- artist_cyl32/Cylinder: 68 pins, residual about 4e-15, zero diagnostics
  in the validated capture;
- artist_cyl_multiseam (6 strips): 76 band pins on two straight rows,
  residual about 9e-7 (float32 capture noise), zero diagnostics.
```

Known limitation:

```text
artist_cross_band: the side band solves with aligned columns (before Slice N
its bottom row was silently mirrored: the closed rim's ends sat on the wrong
seam sides, residual 5e-15, zero diagnostics). The two planar end patches
close their loops only to 0.004; since plan Slice S the solve absorbs
drift of 1 mm per metre of island span, and they solve. (Since plan Slice
AK an island without a rigid frame measures that span as the larger of its
two axis spans, on both axes.)

artist_cyl_multiseam is RESOLVED (plan Slice L1). The collapse was a Layer 3
ConnectedDirectionFamily leak through curved shared chains that welded the
top and bottom rims into one family. The straight-hinge transport rule fixed
it in Layer 3; the G5a solve itself is unchanged and must still not gain
local traversal heuristics.

Rail contract: G0 DD-46/DD-47 (v1.6); background in
`docs/architecture/scaffold_rail_trace_contract_draft.md`.
```

## Tier 3 validation (buildings.blend, Blender 4.5.9, 2026-09)

`dev/tools/blender_smoke/` runs the real read and write boundaries headless on
the 13 seamed objects of the artist file; the baseline lives in
`dev/tools/blender_smoke/baselines/buildings_seamed.json`. All objects keep
zero axis-parallel violations, zero seam-length mismatches, zero opposite-side
family glue, zero loops changed outside the solved faces and zero node/frame
mismatches. After Slice N 60 of 62 islands have a rigid unfolded frame (the
frame-free bipartition no longer runs there), 97 of 10214 runs stay OBLIQUE,
and the remaining structure signals are 5 island lines through curved runs
and 10 patches outside a rigid frame (warped n-gons folded around a corner).

After Slice O (2026-11) 2094 island rails have more than one run; 2090 are
ordered and 4 stay unordered at nodes touched by more than two stations
of one family. No island rail splits an island line or runs against the frame
(rail_frame_conflicts 0). The fold-back repair (Slice O1) raised island
lines 7606 -> 7646; pins, Layer 5 diagnostics and OBLIQUE runs are
unchanged.

After Slice P (2026-11) the island tree takes rigid seams first: patches
outside the frame 10 -> 5 (only warped n-gons folded around a corner
remain), OBLIQUE runs 97 -> 65, pins 6926 -> 6957, Layer 5 diagnostics
36 -> 31; invariants and rail/frame conflicts stay 0.

After Slice R (2026-11) warp is measured at the patch scale, so a 2 cm
edge tilted out of a 12 m face no longer warps it: patches outside the
frame 5 -> 3 (one hexagon folded around a box corner, in three objects),
OBLIQUE runs 65 -> 58, pins 6957 -> 6966, Layer 5 diagnostics 31 -> 28,
rigid islands 61 of 62 (walls.012 gains its frame).

After Slice S (2026-11) pins 6966 -> 10104, Layer 5 diagnostics 28 -> 18
(contradictions 20 -> 5), OBLIQUE runs 58 -> 102 (runs tilted more than
about 5 degrees in the frame), island lines not straight 5 -> 10;
invariants stay 0.

After Slice T (2026-11) jogs go OBLIQUE alone: contradictions 5 -> 0,
island lines not straight 10 -> 0, 17 jogs, pins 10104 -> 10176, OBLIQUE
runs 102 -> 113; invariants stay 0.

After Slice U (2026-11) islands 62 -> 355 (354 framed), pins 10176 ->
10112, OBLIQUE runs 113 -> 194, Layer 5 diagnostics 20 -> 28,
contradictions 0; no island overlaps itself between patches.

After Slice W Stage B (2026-11) a zigzag Chain is one chord run only for a
side where it is a surface line: on the 13 buildings objects jogs 25 -> 15,
Layer 5 diagnostics 28 -> 18, pins 10112 -> 10138, OBLIQUE runs 194 -> 188.

After Slice X (2026-11) a frame-free island takes its axes from right
corners on the patch surface: the buildings baseline is identical (one
frame-free island, unchanged); on the in-repo captures bipartition
conflicts 11 -> 0 and pins 725 -> 753.

After Slice Y (2026-11) an island that is one patch with a STRAIGHT_STRIP
FeatureConstraint (Layer 4, user option `straighten_strips`) takes the
strip layout instead of the rigid frame or the frame-free branch: frame
value STRIP, opposite uses on one axis with equal length. With the option
off nothing changes; the buildings baseline is identical.

After Slice AF (2026-11) an island that is one patch with a STRAIGHT_LADDER
FeatureConstraint (a bevel strip confirmed by a mark, G0 DD-54) is laid
from the constraint alone: frame value LADDER, every boundary vertex
occurrence pinned at the constraint's place, rail runs AXIS_A and end runs
AXIS_B, no equation solved (residual 0), no stations. Invariants 1, 2, 4
and 9 hold on such islands; 3, 5 and 7 do not apply (no stitched seam, no
frame); 6 is not checked, as for STRIP (the axes come from the
constraint); 8 adds nothing (every vertex is already pinned). Every seam
of such a patch is refused in island assembly unless a user filter joins
one of its seams (plan Slice AH); then the patch lies in its quilt and the
ladder layout is not applied (since Slice AI the quilt may keep the
strip's rails together, see below). If a run end is not in the constraint the island keeps its
normal layout with a diagnostic. The buildings baseline is identical (no
marks there); the smoke tool runs Layer 4 only with --straighten-strips.

After Slice AH (2026-11) the Tier 3 default baseline is identical: the
smoke tool runs without the user filter unless `--world-up` is given, and
with no filter every output equals a run without pass 3. `--unwrap-quilts`
checks write_quilt_uvs (seam flags unchanged, unsolved faces and other
objects untouched, vertex, edge and face selection flags and the object
selection restored). On the reference Main_wall of the parity scene (not
part of this baseline; filter off, written from Object Mode): with the
slit-seam rule
the UV cut set went from 12 to 312 edges; after the quilt write flipped
faces 152 -> 98 and the mean corner angle error 6.62 -> 2.86 degrees.

After Slice AI (2026-11) a marked strip whose two rails are straight on its
surface gets no STRAIGHT_LADDER constraint and is laid like any patch, and
a frame-free quilt keeps the two rails of a ladder strip together
(quilt_ladders.py). The Tier 3 default baseline is identical (13 objects;
no marks there). The `--unwrap-quilts` run now also calls write_quilt_uvs
with partial selections in vertex, edge and face select modes from Object
Mode and Edit Mode, a hidden target, a hidden solved face and another
object in Edit Mode, and compares the state before and after; five
deliberately broken writers each fail it, and the real writer gives 0
errors. On the user's mesh with +Z the bottom quilt keeps 61 pins and its
pinned-edge length error against 3D goes from a mean of 0.048 to 0.0077
(max 0.624 to 0.084); after Blender's fill that quilt has 10 overlapping
triangle pairs and 2 self-intersecting faces at the corner where f36's
stitched rail turns around f111 over an unpinned 1.4 mm bridge run (none
before the slice; a stated limit, see the plan). Resolved by Slice AK, see
below: the cause was that the two sides of the seam f36/f111 were two
lines and the ladder was read along one axis only.

After Slice AJ (2026-11-15) a STRAIGHT_STRIP constraint names its rail
pair, which is AXIS_A (without one, the pair with the longer target as
before), and its free ends: the end uses that are not one surface line.
A free end keeps only its two end points (the rail ends, tied across by
its runs); its inner vertices get no coordinate, no pin and no stations
(IslandSkeleton.fill_run_ids) and are left to Blender's fill. An end that
is one surface line is laid straight as before. With default options
every Layer 5 output is identical to the run before the slice; the Tier 3
baseline is identical (13 objects). With strips on, the column body f1
after Blender 4.5's fill: 34 pins, 3.59 degrees of mean corner angle
error, edge error 0.087, 0 flips, 0 overlaps (before: 76 pins, 3.98,
0.096).

After Slice AK (2026-11-15) an island without a rigid frame joins the
island lines of the two sides of a stitched Chain: two signed runs of two
different uses of a stitched Chain over the same Chain segments are one
line (frame_free.join_stitched_lines), oriented by the uses' orientation
signs and the run signs (G0 DD-47, DD-51). A ladder strip in such a quilt
is read in pieces where its stitched rail turns from one axis to the other
(quilt_ladders.py, G0 DD-54). The drift of such an island is 1 mm per metre
of the larger of its two axis spans, on both axes (the constant of Slice S
is unchanged; it was the span along the solved axis). With the filter off
pins, roles, outcomes and ties are identical on every capture, the 13
buildings and the user's mesh; only signs of OBLIQUE runs (which give no
equations) and "not reached" diagnostics on b_ring_s1, d_cyl_s2,
e_arch_s2_n20 and f_rect_inarc differ. The Tier 3 baseline is identical (13
objects; no frame-free islands there). On the user's mesh with +Z the
bottom quilt after Blender 4.5's fill: overlapping triangle pairs 10 -> 0,
self-intersecting faces 2 -> 0, flips 0 -> 0, pinned source vertices 40 ->
61, strip f36 shear between its rails 1.68 / 35.57 -> 0.01 / 0.13 degrees
(mean / max); the mean corner angle error rises 4.00 -> 5.28 degrees and
the pinned-edge error 0.0071 -> 0.0335, because the band f111 is now laid
straight and the curved middle of its inner side (OBLIQUE) bulges in the
fill. (Corrected 2026-11-15, measured in the study of Slice AL: the pins
forced that middle to 3.522 m for 2.889 m in 3D and the fill laid it as a
zigzag of up to 0.036 m across, not a bulge. Laid straight since Slice AL.)

After Slice AL (2026-11-15) the stitched rail of a marked ladder strip in
an island without a rigid frame is one island line between the right
corners, plain or bridged, that Layer 3 records between runs of its Chain
(frame_free.join_marked_rails; G0 DD-47, DD-54). On a rail the mark made
from several lines the runs of its Chain give no length equation, and its
run-end nodes are stations by 3D length between its laid nodes; the joins
of an island are made together or not at all. With the filter off every
capture, the 13 buildings and the user's mesh are identical in every pin,
role, sign, outcome, tie and diagnostic; the Tier 3 baseline is identical
(13 objects) and the quilt smoke differs only in timing. On the user's
mesh with +Z the bottom quilt after Blender 4.5's fill: pinned source
vertices 61 -> 69; overlapping triangle pairs, self-intersecting faces and
flips 0 -> 0; mean / max corner angle error 5.28 / 31.6 -> 4.49 / 33.9
degrees (f111 5.20 / 23.3 -> 3.20 / 8.4); f73 shear between its rails
0.55 / 2.02 -> 0.00 / 0.00 degrees; pinned-edge error 0.0335 -> 0.0468.
f111's inner side is laid straight at 1.101 of its 3D length on every edge
(the user's own layout: 1.095), its outer side at 1.000. The top quilt
(noisy f0) keeps its Layer 3 lines and has no pins, as before.

After Slice AM (2026-11-23) the axis solve takes every equation's sign as
given; the step that turned an equation between the same two cross
components by the 3D dot of run directions is gone (it could act only in
islands without a rigid frame, and flipped nothing on 38 captures with
the filter off and with +Z). In an island without a rigid frame a line
the mark made from several lines keeps its rail lengths unless they
contradict; the shorter of contradicting marked lines yields first
(skeleton._solve_axis_yielding), and the drift is taken once with every
signed run. Against the code before the slice, every pin, role, sign,
line, coordinate, outcome, tie and diagnostic is identical with the
filter off on all 38 captures (13 bevel cases with the user's mesh, 8
in-repo artist captures, 4 parity references, 13 building captures);
with +Z only the text of f73's diagnostic in the user's bottom quilt and
the unmeasured set and diagnostic of d_cyl_s2 islands 1 and 2 change, no
pin moves. The Tier 3 baseline is identical (13 objects) and the quilt
smoke differs only in timing. A flat band bent 100, 120 or 180 degrees
between two marked ladder strips (synthetic) was not laid at all before
(two contradictory equations from the dot step) and now pins 52, 60 or
84 vertices, the outer rail at its 3D length and the inner one at 3.000
of it. With Layer 3 families emulated as stopping after 15 degrees of
accumulated turn (measurement only) the user's bottom quilt keeps its 69
pinned source vertices and its layout; before the slice it had none and
folded.

After Slice Z (2026-11) pins are consistent and complete: on the 13
buildings objects the framed pins that sat beyond drift from their frame
position go 2161 -> 0 (largest distance 152 m -> 5.8 cm), pins 10138 ->
11112 (948 stations). Roles, islands, invariants and diagnostics are
unchanged.
