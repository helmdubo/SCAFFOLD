"""
Layer: 5 - Runtime

Rules:
- Selection-wide skeleton solve per docs/phases/G5a_skeleton_runtime.md.
- Solve nodes are occurrence-level; cut seam sides stay split, stitched
  seam sides are unioned by shared source vertex.
- One length equation per RUN connecting its OWN endpoints.
- Island lines are the pieces of the Layer 3 rail cut by the island (its runs
  and stitched hinges): a family that crosses a cut seam splits into several
  island lines (plan Slice Q). In an island without a rigid frame the runs
  of the two uses of a stitched Chain that cover the same Chain segments are
  one line (one UV per vertex in a quilt; frame_free.join_stitched_lines,
  plan Slice AK); a rigid frame already places both sides alike.
- Axis roles and run orientation come from the island's unfolded frame
  (stitch-tree parallel transport) when every island patch is planar;
  an island without one bipartitions its lines into axes by the right
  corners of its patch surfaces (Layer 3 RunCornerRelation), takes
  in-line run signs from its ordered island rails and one sign per line
  from the handedness of those right corners (convex turns left, reflex
  right); an unordered rail or a line the corners contradict stays
  unsigned with a diagnostic, and a signed axis line the corners do not
  tie to the island's longest line is reported. A right corner turned over
  one bridge run (Layer 3 RunBridgedCornerRelation) links and orients the
  lines of its arriving and leaving runs as a RIGHT corner does; a bridge
  whose own line got no axis (OBLIQUE) is laid by one vector equation per
  axis from the two corner turns. A line the corners never reach stays OBLIQUE with a
  diagnostic. No world axes; roles and
  signs read no 3D directions, and the axis solve uses the signs as they
  are (plan Slice AM).
- A Layer 4 STRAIGHT_STRIP FeatureConstraint (the only feature channel,
  G0 DD-26) lays an island of exactly its one patch as a rectangle: the
  constraint's loop order and rail pair give axes and signs, its target
  lengths scale the runs; a free end keeps only its two end points (its
  inner vertices are left to the fill). A constraint on a patch that shares its island is not applied and
  the island gets a diagnostic. Layer 5 recognises no strips itself.
- A Layer 4 STRAIGHT_LADDER FeatureConstraint (a marked bevel strip, an
  island by itself) places every boundary vertex of its patch where the
  constraint says (frame LADDER): rails on v = 0 and v = width, profile
  lines at their u. Layer 5 only turns u around when the loop walks rail A
  from end B to end A, so the layout is not mirrored; it reads no ladder,
  face or 3D direction. A STRAIGHT_LADDER strip that shares a frame-free
  quilt is read after line orientation by quilt_ladders.py (plan Slice AI):
  it gives no axis, only keeps its two rails together, piece by piece where
  its stitched rail turns from one axis to the other (plan Slice AK).
  Before the bipartition its stitched rail is made one line between the
  right corners Layer 3 records on the rail's Chain (frame_free.
  join_marked_rails, plan Slice AL). The runs of that Chain on a line the
  join made from several lines keep their length equations unless letting
  them go removes the contradiction or leaves fewer contradictory
  equations among the other runs (plan Slice AM): every axis is solved
  with them first; while the axis has contradictory equations, such lines
  are tried alone shortest first by 3D rail length (ties together), then
  the shortest k of them together for k = 2 .. n, and a tried set yields
  (its runs give no length equation) when it has that effect; after a
  yield the trial starts again from the shortest; only the kept solve's
  diagnostics stay. After the solve the run-end nodes of a rail that
  yielded are stations between its laid nodes
  (frame_free.station_marked_rails). The joins of an island are made
  together or not at all (none when the joined lines' bipartition meets a
  conflict), and the seed is chosen by the lengths before the joins.
- Island rails: Layer 3 cuts each family's ScaffoldRail by the island (its
  runs and stitched hinges) and orders the pieces; Layer 5 checks them
  against the unfolded frame and never orders a line itself.
- The frame-free consumer of DD-47/49/51/52 (axis bipartition, line
  orientation by the corner turn law, bridge vectors, unreached lines) is
  frame_free.py.
- The per-axis solve is axis_solve.py: every equation group has its own
  gauge; a framed island anchors each group to its frame coordinates.
  Drift absorbed: a framed island shares its frame drift with the jog
  check (plan Slice U); a frame-free island takes 1 mm per metre of the
  larger of its two axis spans on both axes, taken once with every signed
  run measured, before any line the mark made yields (plan Slices AK,
  AM); a strip island
  keeps 1 mm per metre of each axis' own span.
- Contradictions -> UNCONSTRAINED + diagnostics, never silent smearing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import fsum
from typing import Any, Mapping

from scaffold_core.layer_2_geometry.measures import EPSILON, cross, dot, normalize
from scaffold_core.layer_3_relations.model import ScaffoldRailSegment
from scaffold_core.layer_3_relations.scaffold_rails import cut_scaffold_rail, rail_member_endpoints
from scaffold_core.layer_4_features.model import FeatureConstraintKind
from scaffold_core.layer_5_runtime import frame_free, quilt_ladders
from scaffold_core.layer_5_runtime.axis_solve import (
    RESIDUAL_TOLERANCE,
    RESIDUAL_TOLERANCE_PER_SPAN,
    AxisSolve,
    axis_span,
    solve_axis,
)
from scaffold_core.layer_5_runtime.islands import (
    PLANAR_PATCH_MIN_NORMAL_DOT,
    IslandAssembly,
    SeamRigidity,
    identity as _identity,
    is_rigid_seam,
    rotate as _rotate,
    seam_rigidity,
    unfold_rotation,
)
from scaffold_core.layer_5_runtime.strip_development import DEVELOPED_FRAME

# A run takes an axis in the rigid unfolded frame only within the planar
# tolerance angle (~5 degrees, plan Slice S); steeper runs stay OBLIQUE.
AXIS_CLASS_MIN_COS = PLANAR_PATCH_MIN_NORMAL_DOT
NODE_FRAME_TOLERANCE = 1e-6  # relative to the island extent
UNFOLDED_FRAME = "UNFOLDED"
FRAME_FREE = "FRAME_FREE"
STRIP_LAYOUT = "STRIP"  # an applied STRAIGHT_STRIP FeatureConstraint
LADDER_LAYOUT = "LADDER"  # an applied STRAIGHT_LADDER FeatureConstraint


@dataclass(frozen=True)
class IslandSkeleton:
    island_id: str
    node_by_run_end: Mapping[tuple[str, str], str]
    axis_role_by_run: Mapping[str, str]
    axis_a: AxisSolve
    axis_b: AxisSolve
    diagnostics: tuple[str, ...]
    line_by_run: Mapping[str, str] = field(default_factory=dict)
    orientation_by_run: Mapping[str, float] = field(default_factory=dict)
    frame: str = FRAME_FREE
    node_frame_mismatches: tuple[str, ...] = ()
    vertex_by_run_end: Mapping[tuple[str, str], str] = field(default_factory=dict)
    rail_segments: tuple[ScaffoldRailSegment, ...] = ()
    rail_frame_conflicts: tuple[str, ...] = ()
    # Vector of a bridge from a bridged right corner or a certified strip.
    bridge_vector_by_run: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    # Ladder island: (vertex occurrence, patch) -> (source vertex, (u, v)) of
    # every boundary vertex, as the STRAIGHT_LADDER constraint places it.
    ladder_pins: Mapping[tuple[str, str], tuple[str, tuple[float, float]]] = field(default_factory=dict)
    # Quilt holding STRAIGHT_LADDER strips (plan Slice AI): the outcome per
    # strip patch (quilt_ladders.QUILT_LADDER_*), and the free-rail vertices
    # of the strips read, placed by their profile lines after the solve.
    quilt_ladder_by_patch: Mapping[str, str] = field(default_factory=dict)
    ladder_ties: tuple[quilt_ladders.LadderTie, ...] = ()
    # Strip island: the runs of its free ends (STRAIGHT_STRIP
    # free_end_patch_chain_ids), left to the fill: no stations, and their
    # inner nodes keep no coordinate.
    fill_run_ids: frozenset[str] = frozenset()
    # Frame-free quilt: the runs of a line the mark of a ladder strip made from
    # several lines that yielded its length (plan Slices AL, AM); they give
    # no length equation.
    unmeasured_run_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _IslandFrame:
    """Rigid unfolding of a planar island into its root patch plane."""

    rotation_by_patch: Mapping[str, tuple]
    offset_by_patch: Mapping[str, tuple]
    normal: tuple


@dataclass(frozen=True)
class _SelectionLookups:
    """Read-only lookups over the selection, shared by every island solve."""

    evidence_by_id: Mapping[str, Any]
    patch_chain_by_id: Mapping[str, Any]
    source_of_vertex: Mapping[str, str]
    position_of_source: Mapping[str, tuple]
    vertices_of_edge: Mapping[str, frozenset]
    faces_of_edge: Mapping[str, frozenset]
    fan_faces: Mapping[tuple[str, str], frozenset]
    fan_vertices: Mapping[tuple[str, str], frozenset]
    rigidity: SeamRigidity
    family_by_member: Mapping[str, Any] = field(default_factory=dict)
    rail_endpoints: Mapping[str, Any] = field(default_factory=dict)


def build_island_skeletons(
    context: Any, assembly: IslandAssembly, *, row_solver=None, development=None,
) -> tuple[IslandSkeleton, ...]:
    relations = context.relation_snapshot
    geometry = context.geometry_facts
    lookups = _selection_lookups(context)
    strip_by_island, strip_notes_by_island = _strip_constraints_by_island(context, assembly)
    ladders_by_island = quilt_ladders.quilt_ladders_by_island(context, assembly)
    skeletons = []
    for island in assembly.islands:
        skeletons.append(_island_skeleton(
            island, assembly, relations, geometry, lookups,
            strip_by_island.get(island.id), strip_notes_by_island.get(island.id, ()),
            ladders_by_island.get(island.id, ()), row_solver=row_solver, development=development,
        ))
    return tuple(skeletons)


def _strip_constraints_by_island(context: Any, assembly: IslandAssembly):
    """STRAIGHT_STRIP and STRAIGHT_LADDER constraints that apply, and notes for those that do not.

    A constraint applies only to an island made of its one patch; otherwise
    the island gets a diagnostic naming the patch (never silently dropped).
    Island assembly stitches a ladder patch only where the user filter joins
    it to its quilt (plan Slice AH); the quilt then lays it and reads the
    constraint there (quilt_ladders.py, plan Slice AI), so it gets no note
    here.
    """

    features = getattr(context, "feature_snapshot", None)
    if features is None:
        return {}, {}
    island_by_id = {island.id: island for island in assembly.islands}
    applied: dict[str, Any] = {}
    notes: dict[str, list[str]] = {}
    for constraint in features.constraints:
        if constraint.kind not in (FeatureConstraintKind.STRAIGHT_STRIP, FeatureConstraintKind.STRAIGHT_LADDER):
            continue
        patch_id = str(constraint.patch_id)
        island_id = assembly.island_by_patch_id.get(patch_id)
        if island_id is None:
            continue
        if tuple(island_by_id[island_id].patch_ids) == (patch_id,):
            applied[island_id] = constraint
        elif constraint.kind is FeatureConstraintKind.STRAIGHT_STRIP:
            notes.setdefault(island_id, []).append(
                f"strip constraint not applied, patch shares its island: {patch_id}"
            )
    return applied, {island_id: tuple(messages) for island_id, messages in notes.items()}


def _selection_lookups(context: Any) -> _SelectionLookups:
    relations = context.relation_snapshot
    topology = context.topology_snapshot
    geometry = context.geometry_facts
    source = context.source_snapshot
    evidence = relations.patch_chain_directional_evidence
    faces_of_edge: dict[str, set[str]] = {}
    for face_id, face in source.faces.items():
        for edge_id in face.edge_ids:
            faces_of_edge.setdefault(str(edge_id), set()).add(str(face_id))
    fan_faces: dict[tuple[str, str], set[str]] = {}
    fan_vertices: dict[tuple[str, str], set[str]] = {}
    for fan in geometry.local_face_fan_facts.values():
        fan_faces.setdefault((str(fan.patch_id), str(fan.vertex_id)), set()).update(
            str(face_id) for face_id in fan.source_face_ids
        )
        fan_vertices.setdefault((str(fan.patch_id), str(fan.source_vertex_id)), set()).add(str(fan.vertex_id))
    return _SelectionLookups(
        evidence_by_id={e.id: e for e in evidence},
        patch_chain_by_id={str(pc.id): pc for pc in topology.patch_chains.values()},
        source_of_vertex={
            str(vertex_id): (str(vertex.source_vertex_ids[0]) if vertex.source_vertex_ids else str(vertex_id))
            for vertex_id, vertex in topology.vertices.items()
        },
        position_of_source={str(vertex_id): vertex.position for vertex_id, vertex in source.vertices.items()},
        vertices_of_edge={
            str(edge_id): frozenset(str(vertex_id) for vertex_id in edge.vertex_ids)
            for edge_id, edge in source.edges.items()
        },
        faces_of_edge={edge_id: frozenset(faces) for edge_id, faces in faces_of_edge.items()},
        fan_faces={key: frozenset(faces) for key, faces in fan_faces.items()},
        fan_vertices={key: frozenset(vertices) for key, vertices in fan_vertices.items()},
        rigidity=seam_rigidity(context),
        family_by_member={
            member: family
            for family in relations.connected_direction_families
            for member in family.member_directional_evidence_ids
        },
        rail_endpoints=rail_member_endpoints(relations.run_endpoint_junctions),
    )


def _island_skeleton(island, assembly, relations, geometry, lookups, strip=None, strip_notes=(), ladders=(),
                     *, row_solver=None, development=None):
    diagnostics: list[str] = list(strip_notes)
    patch_ids = set(island.patch_ids)
    runs = tuple(e for e in lookups.evidence_by_id.values() if str(e.patch_id) in patch_ids)
    node_by_run_end, vertex_by_run_end = _node_map(island, runs, relations, lookups, geometry)
    for run_id, role in sorted(set(node_by_run_end) - set(vertex_by_run_end)):
        diagnostics.append(
            f"run end on a seam-cut mid-chain vertex touches both seam sides: {run_id}:{role} -> unpinned"
        )
    rail_segments = _island_rail_segments(island, runs, lookups)
    line_of = rail_line_of = _lines_from_segments(rail_segments)
    if strip is not None and strip.kind is FeatureConstraintKind.STRAIGHT_LADDER:
        ladder_layout = _ladder_layout(strip, runs, node_by_run_end, vertex_by_run_end, diagnostics)
        if ladder_layout is not None:
            return _ladder_skeleton(island, ladder_layout, node_by_run_end, vertex_by_run_end, line_of,
                                    rail_segments, diagnostics)
        strip = None
    strip_layout = None if strip is None else _strip_layout(strip, runs, node_by_run_end, diagnostics)
    frame = None
    if strip_layout is None and development is None:
        frame = _unfolded_frame(island, assembly, geometry, lookups)
    length_of = None
    frame_coordinates = {"AXIS_A": None, "AXIS_B": None}
    bridge_vectors: dict[str, tuple[float, float]] = {}
    ladder_ties: tuple[quilt_ladders.LadderTie, ...] = ()
    ladder_outcomes: dict[str, str] = {}
    marked_rails: tuple[frame_free.MarkedRail, ...] = ()
    marked_lines: tuple[frame_free.MarkedLine, ...] = ()
    if development is not None:
        # A patch may bend. Its individual run vectors are metric bridges
        # in one common frame, with no snapping of sloping profiles.
        roles = {e.id: "OBLIQUE" for e in runs}
        signs = {}
        for e in runs:
            a = development[e.patch_id, e.start_source_vertex_id]
            b = development[e.patch_id, e.end_source_vertex_id]
            bridge_vectors[e.id] = b[0] - a[0], b[1] - a[1]
        mismatches = ()
        drift = RESIDUAL_TOLERANCE
        diagnostics.append(f"{DEVELOPED_FRAME} isometric profile bridges")
    elif strip_layout is not None:
        roles, signs, length_of = strip_layout
        mismatches = ()
        drift = None  # a strip island: each axis absorbs drift per metre of its own span
    elif frame is None:
        bridged = relations.run_bridged_corner_relations
        signs = _rail_signs(rail_segments, line_of, diagnostics)
        line_of, signs, length_by_line = frame_free.join_stitched_lines(
            runs, line_of, signs, island.stitched_chain_ids, diagnostics
        )
        if length_by_line is None:
            length_by_line = frame_free.line_lengths(runs, line_of)
        axis_by_line = None
        if ladders:
            line_of, signs, length_by_line, axis_by_line, marked_rails = _join_marked_rails(
                island, runs, line_of, signs, length_by_line, ladders, vertex_by_run_end, relations, lookups,
                diagnostics,
            )
            # The rail's Chain on a line the mark made is straight; its length holds unless it contradicts.
            marked_lines = frame_free.marked_lines(marked_rails, runs, line_of)
        if axis_by_line is None:
            axis_by_line = frame_free.bipartition_families(
                runs, line_of, relations.run_corner_relations, diagnostics, bridged, length_by_line
            )
        roles = {
            e.id: axis_by_line.get(line_of.get(e.id), "OBLIQUE")
            for e in runs
        }
        frame_free.orient_lines_by_corners(
            runs, line_of, axis_by_line, signs, relations.run_corner_relations, diagnostics, bridged, length_by_line
        )
        if ladders:
            length_of, ladder_ties, ladder_outcomes = quilt_ladders.read_quilt_ladders(
                ladders, island, runs, roles, signs, vertex_by_run_end, lookups.patch_chain_by_id, diagnostics
            )
        bridge_vectors = frame_free.bridge_vectors(runs, roles, signs, bridged, diagnostics)
        frame_free.report_unreached_lines(runs, line_of, axis_by_line, bridge_vectors, diagnostics)
        mismatches: tuple[str, ...] = ()
        drift = _island_drift(runs, roles, signs, node_by_run_end, length_of, bridge_vectors)
    else:
        framed = tuple(e for e in runs if str(e.patch_id) in frame.rotation_by_patch)
        ladder_outcomes = quilt_ladders.rigid_frame_outcomes(ladders, frame.rotation_by_patch, diagnostics)
        direction_of = {e.id: e.direction for e in runs}
        direction_of.update({
            e.id: _rotate(frame.rotation_by_patch[str(e.patch_id)], e.direction) for e in framed
        })
        for patch_id in sorted(patch_ids - set(frame.rotation_by_patch)):
            diagnostics.append(f"patch outside the rigid island frame: {patch_id} -> OBLIQUE")
        drift = RESIDUAL_TOLERANCE_PER_SPAN * _frame_extent(frame, framed, lookups.position_of_source)
        roles, signs = _frame_roles_and_signs(
            runs, framed, line_of, direction_of, frame.normal, diagnostics, drift
        )
        mismatches = _node_frame_mismatches(frame, framed, node_by_run_end, lookups.position_of_source)
        axes = _frame_axes(framed, line_of, direction_of, frame.normal)
        if axes is not None:
            frame_coordinates = _frame_coordinates(
                frame, framed, node_by_run_end, lookups.position_of_source, axes
            )
    # A strip island takes its axes from the constraint, not from its lines:
    # the rail/line check does not apply to it. The check compares the rail
    # pieces with the lines cut from them, before stitched sides are joined.
    rail_conflicts = (
        () if strip_layout is not None
        else _island_rail_conflicts(rail_segments, rail_line_of, roles, signs, frame is not None)
    )
    yielded: dict[tuple[str, str], frame_free.MarkedYield] = {}
    solves = []
    for index, axis_name in enumerate(("AXIS_A", "AXIS_B")):
        solve, axis_yielded = _solve_axis_yielding(
            axis_name, marked_lines, diagnostics, runs=runs, roles=roles, signs=signs,
            node_by_run_end=node_by_run_end, drift=drift, length_of=length_of,
            frame_coordinate_by_node=frame_coordinates[axis_name],
            bridge_offset_by_run={run_id: vector[index] for run_id, vector in bridge_vectors.items()},
        )
        solves.append(solve)
        yielded.update(axis_yielded)
    axis_a, axis_b = solves
    unmeasured = frozenset(
        run_id for line in marked_lines if (line.chain_id, line.line_id) in yielded for run_id in line.run_ids
    )
    if marked_lines:
        # One diagnostic per rail the mark made one line; a rail that yielded gets stations by 3D length.
        stationed = frame_free.station_marked_rails(
            marked_rails, yielded, runs, roles, signs, node_by_run_end,
            {"AXIS_A": axis_a.coordinate_by_node, "AXIS_B": axis_b.coordinate_by_node}, diagnostics,
        )
        axis_a = replace(axis_a, coordinate_by_node=stationed["AXIS_A"])
        axis_b = replace(axis_b, coordinate_by_node=stationed["AXIS_B"])
    # A node with no equation on either axis is not on the skeleton: the
    # frame alone would pin it, so it keeps no coordinate (stays fabric).
    frame_only = axis_a.frame_only_nodes & axis_b.frame_only_nodes
    if frame_only:
        axis_a, axis_b = (
            replace(solve, coordinate_by_node={
                node: value for node, value in solve.coordinate_by_node.items() if node not in frame_only
            })
            for solve in (axis_a, axis_b)
        )
    fill_runs: frozenset[str] = frozenset()
    if strip_layout is not None and strip.free_end_patch_chain_ids:
        # A free strip end is left to the fill: its runs still tie the rail
        # ends across, but its inner nodes keep no coordinate (no pin) and its
        # runs get no stations (no straight line).
        free_uses = {str(use) for use in strip.free_end_patch_chain_ids}
        fill_runs = frozenset(e.id for e in runs if str(e.patch_chain_id) in free_uses)
        kept = {node_by_run_end[(e.id, role)] for e in runs if e.id not in fill_runs for role in ("START", "END")}
        inner = {node_by_run_end[(run_id, role)] for run_id in fill_runs for role in ("START", "END")} - kept
        if inner:
            axis_a, axis_b = (
                replace(solve, coordinate_by_node={
                    node: value for node, value in solve.coordinate_by_node.items() if node not in inner
                })
                for solve in (axis_a, axis_b)
            )
    if ladder_ties:
        ladder_outcomes, ladder_ties = quilt_ladders.drop_strips_without_pins(
            ladder_outcomes, ladder_ties, runs, node_by_run_end,
            set(axis_a.coordinate_by_node) & set(axis_b.coordinate_by_node), diagnostics,
        )
    if development is not None:
        layout = DEVELOPED_FRAME
    elif strip_layout is not None:
        layout = STRIP_LAYOUT
    else:
        layout = FRAME_FREE if frame is None else UNFOLDED_FRAME
    skeleton = IslandSkeleton(
        island.id, node_by_run_end, roles, axis_a, axis_b, tuple(diagnostics),
        line_by_run=line_of,
        orientation_by_run=signs,
        frame=layout,
        node_frame_mismatches=mismatches,
        vertex_by_run_end=vertex_by_run_end,
        rail_segments=rail_segments,
        rail_frame_conflicts=rail_conflicts,
        bridge_vector_by_run=bridge_vectors,
        quilt_ladder_by_patch=ladder_outcomes,
        ladder_ties=ladder_ties,
        fill_run_ids=fill_runs,
        unmeasured_run_ids=unmeasured,
    )
    if row_solver is not None and layout == UNFOLDED_FRAME and frame_coordinates["AXIS_A"] is not None:
        return row_solver(skeleton, runs, lookups, frame_coordinates, drift)
    return skeleton


def _join_marked_rails(island, runs, line_of, signs, length_by_line, ladders, vertex_by_run_end, relations, lookups,
                       diagnostics):
    """The mark joins of a frame-free quilt, made together or not at all (plan Slice AL).

    The stitched rail of each ladder strip the quilt could read is made one
    line (frame_free.join_marked_rails). A line the mark made may yield
    its length in the solve (plan Slice AM), so the bipartition (and later
    the orientation) is seeded by the lengths before the joins: a joined line keeps the id of
    its longest part and counts as that part alone. If the bipartition of
    the joined lines meets a conflict (a line held on both axes), no join is
    made: the lines, signs and lengths stay as they were, the bipartition is
    that of those lines (with its own diagnostics), and one diagnostic names
    the strips whose rails were not joined. It states only what was seen
    with the rails joined: the lines without the joins may conflict too, and
    then the result is the same as without the mark. Returns the lines, signs, seed lengths, axis per line
    (None: not yet bipartitioned) and the MarkedRail stretches.
    """

    bridged = relations.run_bridged_corner_relations
    patch_chain_by_id, source_of = lookups.patch_chain_by_id, lookups.source_of_vertex
    rail_uses = quilt_ladders.stitched_rail_uses(ladders, island, runs, vertex_by_run_end, patch_chain_by_id)
    use_ends = {
        use: frozenset(
            source_of.get(str(vertex), str(vertex))
            for vertex in (patch_chain_by_id[use].start_vertex_id, patch_chain_by_id[use].end_vertex_id)
        )
        for uses in rail_uses.values() for use in uses
    }
    scratch: list[str] = []
    joined_line_of, joined_signs, rails = frame_free.join_marked_rails(
        runs, line_of, signs, length_by_line, rail_uses, use_ends, relations.run_corner_relations, bridged, scratch,
    )
    if not any(rail.line_count > 1 for rail in rails):
        diagnostics.extend(scratch)
        return line_of, signs, length_by_line, None, rails
    seed_lengths = {line_id: length_by_line[line_id] for line_id in set(joined_line_of.values()) if line_id in length_by_line}
    axis_by_line = frame_free.bipartition_families(
        runs, joined_line_of, relations.run_corner_relations, scratch, bridged, seed_lengths
    )
    if "OBLIQUE" in axis_by_line.values():  # a conflict: the joins are not made
        patches = sorted({rail.patch_id for rail in rails if rail.line_count > 1})
        diagnostics.append(f"{frame_free.MARKED_RAILS_KEPT_PREFIX}: {', '.join(patches)}")
        return line_of, signs, length_by_line, None, ()
    diagnostics.extend(scratch)
    return joined_line_of, joined_signs, seed_lengths, axis_by_line, rails


def _solve_axis_yielding(axis_name, marked_lines, diagnostics, **solve):
    """Solve one axis; a line the mark made keeps its length unless yielding it helps (plan Slice AM).

    The axis is solved with every soft run (frame_free.MarkedLine run_ids)
    giving its length equation. While the solve has contradictory equations
    and marked lines with a signed run on this axis have not yielded, sets
    of those lines are tried: first each group alone, shortest first by 3D
    rail length (lines whose lengths tie form one group,
    frame_free.marked_line_groups), then the shortest k groups together for
    k = 2 .. n: each group is tried alone before any two groups together,
    and sets of several groups are always the shortest k. A tried set yields when the solve without
    its soft runs' length equations has no contradiction left, or strictly
    fewer contradictory equations among the other runs (not the set's own
    soft runs) than the solve with them; otherwise it keeps its length and
    the next set is tried. After a yield the trial starts again with the
    new solve from the shortest remaining line. A contradiction no set's
    yield improves stays as solve_axis reports it. Yielding is judged by
    its effect, not by which equations the least squares flags: a
    disagreement may show on one long hard run only, and a contradiction
    between hard lines may smear onto a marked line's runs. Only the kept
    solve's diagnostics are appended. Cost: a round with m groups left
    makes at most 2m - 1 trials and every yield takes at least one group,
    so an axis with n groups takes at most 1 + n^2 solves. solve holds the
    keyword arguments of solve_axis but diagnostics and unmeasured_run_ids.
    Returns the kept AxisSolve and, per (chain_id, line_id) of a line that
    yielded, its frame_free.MarkedYield (the effect of the yield it was
    part of, at that step: a later yield does not refresh it).
    """

    def run(yielded):
        attempt: list[str] = []
        unmeasured = frozenset(
            run_id for line in marked_lines if (line.chain_id, line.line_id) in yielded for run_id in line.run_ids
        )
        return solve_axis(axis_name, diagnostics=attempt, unmeasured_run_ids=unmeasured, **solve), attempt

    roles, signs = solve["roles"], solve["signs"]
    on_axis = [
        line for line in marked_lines
        if any(roles.get(run_id) == axis_name and run_id in signs for run_id in line.run_ids)
    ]
    yielded: dict[tuple[str, str], frame_free.MarkedYield] = {}
    result, kept_diagnostics = run(yielded)
    while result.contradiction_by_run:
        groups = frame_free.marked_line_groups([line for line in on_axis if (line.chain_id, line.line_id) not in yielded])
        candidates = groups + [tuple(line for group in groups[:k] for line in group) for k in range(2, len(groups) + 1)]
        for candidate in candidates:
            keys = {(line.chain_id, line.line_id) for line in candidate}
            trial, trial_diagnostics = run(yielded.keys() | keys)
            own = {run_id for line in candidate for run_id in line.run_ids}
            before = sum(1 for run_id in result.contradiction_by_run if run_id not in own)
            after = sum(1 for run_id in trial.contradiction_by_run if run_id not in own)
            if not trial.contradiction_by_run or after < before:
                note = frame_free.MarkedYield(before - after, len(trial.contradiction_by_run), len(candidate) - 1)
                yielded.update({key: note for key in keys})
                result, kept_diagnostics = trial, trial_diagnostics
                break
        else:
            break  # no set's yield improves the contradiction
    diagnostics.extend(kept_diagnostics)
    return result, yielded


def _island_drift(runs, roles, signs, node_by_run_end, length_of, bridge_vectors) -> float:
    """The drift a frame-free island absorbs on both axes: per metre of its larger axis span.

    Only frame-free islands: a strip island (STRAIGHT_STRIP) keeps the drift
    of each axis' own span, and a framed island the drift of its frame.
    Every signed run counts, the soft runs of a line the mark made too: the
    drift is taken once, before any of them yields (plan Slice AM).

    The layout puts every line exactly on its axis, while a real line may run
    off it by the drift (1 mm per metre, plan Slice S); the error that leaves
    in the cross coordinate grows with the line's length. An equation on one
    axis compares distances between rows that run along the other axis, so
    its disagreement grows with the island's extent along that other axis,
    not with the solved axis' own span (a band 7 m long and 0.4 m wide gets
    7 mm on both axes, not 0.4 mm across).
    """

    return RESIDUAL_TOLERANCE_PER_SPAN * max(
        axis_span(axis_name, runs, roles, signs, node_by_run_end, length_of,
                  {run_id: vector[index] for run_id, vector in bridge_vectors.items()})
        for index, axis_name in enumerate(("AXIS_A", "AXIS_B"))
    )


def _strip_layout(strip, runs, node_by_run_end, diagnostics):
    """Axis roles, signs and run lengths of a STRAIGHT_STRIP island.

    The constraint lists the four uses in loop order. Uses at positions 0 and
    2 share one axis, 1 and 3 the other; the constraint's rail pair is AXIS_A
    (without one, the pair with the longer target). Walking the loop from the
    positive rail gives +A, +B, -A, -B and the rectangle closes unmirrored. Each
    run's length is scaled by target / use length, so opposite sides come out
    equal. Returns None, with a diagnostic, when a use has no runs or the
    uses do not close the loop in the stated order (the END node of use i is
    the START node of use i+1); the island then keeps its normal layout.
    """

    runs_by_use: dict[str, list] = {}
    for e in runs:
        runs_by_use.setdefault(str(e.patch_chain_id), []).append(e)
    uses = [str(pc_id) for pc_id in strip.patch_chain_ids]
    if len(uses) != 4 or any(sum(e.length for e in runs_by_use.get(use, ())) <= EPSILON for use in uses):
        diagnostics.append(f"strip constraint not applied, a side has no runs: {strip.patch_id}")
        return None
    if not _strip_uses_close(uses, runs_by_use, node_by_run_end):
        diagnostics.append(f"strip constraint not applied, its uses do not close the loop: {strip.patch_id}")
        return None
    if strip.rail_pair is not None:
        # A change of diagonals can rotate the starting use of the loop.
        # Choose the positive rail by its own profile, never by face order.
        def rank(index):
            rail = runs_by_use[uses[index]]
            return -fsum(e.length for e in rail), tuple(sorted(str(e.start_source_vertex_id) for e in rail))

        first_a = min((strip.rail_pair, strip.rail_pair + 2), key=rank)
    else:
        first_a = 0 if strip.target_lengths[0] >= strip.target_lengths[1] else 1
    roles = {e.id: "OBLIQUE" for e in runs}
    signs: dict[str, float] = {}
    length_of: dict[str, float] = {}
    for position, use in enumerate(uses):
        step = (position - first_a) % 4
        role = "AXIS_A" if step % 2 == 0 else "AXIS_B"
        sign = 1.0 if step < 2 else -1.0
        use_runs = runs_by_use[use]
        scale = strip.target_lengths[position % 2] / sum(e.length for e in use_runs)
        for e in use_runs:
            roles[e.id] = role
            signs[e.id] = sign
            length_of[e.id] = e.length * scale
    return roles, signs, length_of


def _ladder_layout(ladder_constraint, runs, node_by_run_end, vertex_by_run_end, diagnostics):
    """Roles, signs, node coordinates and pins of a STRAIGHT_LADDER island, all from the constraint.

    The constraint places every boundary vertex occurrence at (u, v): rail A
    on v = 0, rail B on v = width, profile line i at its u. Runs on a rail
    take AXIS_A, runs on an end AXIS_B, other runs stay OBLIQUE. Runs follow
    the loop as the faces wind (DD-51), so when rail A's runs walk from end
    B to end A every u becomes length - u: walking the loop the strip then
    turns left at its convex corners and is not mirrored. A run's sign is
    the direction of its two placed ends along its axis. Returns None, with
    a diagnostic, when a run end is not placed by the constraint or one
    solve node would fall on two places; the island then keeps its normal
    layout.
    """

    ladder = ladder_constraint.ladder
    patch_id = str(ladder_constraint.patch_id)
    place: dict[str, tuple[str, float, float]] = {}
    for line in ladder.profile_lines:
        place[str(line.rail_a.vertex_id)] = (str(line.rail_a.source_vertex_id), line.u, 0.0)
        place[str(line.rail_b.vertex_id)] = (str(line.rail_b.source_vertex_id), line.u, ladder.width)
        for vertex, fraction in line.across:
            place[str(vertex.vertex_id)] = (str(vertex.source_vertex_id), line.u, fraction * ladder.width)
    if any(vertex_by_run_end.get((e.id, role)) not in place for e in runs for role in ("START", "END")):
        diagnostics.append(f"ladder constraint not applied, a run end is not on the ladder: {patch_id}")
        return None
    rail_a = {str(use) for use in ladder.rail_a_patch_chain_ids}
    rails = rail_a | {str(use) for use in ladder.rail_b_patch_chain_ids}
    ends = {str(use) for use in ladder.end_a_patch_chain_ids + ladder.end_b_patch_chain_ids}
    walked = sum(
        place[vertex_by_run_end[(e.id, "END")]][1] - place[vertex_by_run_end[(e.id, "START")]][1]
        for e in runs
        if str(e.patch_chain_id) in rail_a
    )
    if walked == 0.0:
        diagnostics.append(f"ladder constraint not applied, rail A runs have no length: {patch_id}")
        return None

    def position(vertex_id: str) -> tuple[float, float]:
        _source, u, v = place[vertex_id]
        return (ladder.length - u if walked < 0.0 else u, v)

    roles: dict[str, str] = {}
    signs: dict[str, float] = {}
    coordinates: dict[str, dict[str, float]] = {"AXIS_A": {}, "AXIS_B": {}}
    for e in runs:
        start, end = (position(vertex_by_run_end[(e.id, role)]) for role in ("START", "END"))
        use = str(e.patch_chain_id)
        role = "AXIS_A" if use in rails else "AXIS_B" if use in ends else "OBLIQUE"
        roles[e.id] = role
        delta = end[0] - start[0] if role == "AXIS_A" else end[1] - start[1]
        if role != "OBLIQUE" and delta != 0.0:
            signs[e.id] = 1.0 if delta > 0.0 else -1.0
        for run_role, point in (("START", start), ("END", end)):
            node = node_by_run_end[(e.id, run_role)]
            for axis_name, value in zip(("AXIS_A", "AXIS_B"), point):
                if coordinates[axis_name].setdefault(node, value) != value:
                    diagnostics.append(f"ladder constraint not applied, a solve node falls on two places: {patch_id}")
                    return None
    pins = {(vertex_id, patch_id): (source, position(vertex_id)) for vertex_id, (source, _u, _v) in place.items()}
    return roles, signs, coordinates, pins


def _ladder_skeleton(island, layout, node_by_run_end, vertex_by_run_end, line_of, rail_segments, diagnostics):
    """The skeleton of a ladder island: coordinates straight from the constraint, no solve.

    Every node keeps the place the constraint gives it, so the residual is
    zero and no length equation is solved. The rail/line check does not
    apply: the axes come from the constraint, not from the lines.
    """

    roles, signs, coordinates, pins = layout
    axes = tuple(AxisSolve(axis_name, coordinates[axis_name], 0.0, (), 0) for axis_name in ("AXIS_A", "AXIS_B"))
    return IslandSkeleton(
        island.id, node_by_run_end, roles, axes[0], axes[1], tuple(diagnostics),
        line_by_run=line_of,
        orientation_by_run=signs,
        frame=LADDER_LAYOUT,
        vertex_by_run_end=vertex_by_run_end,
        rail_segments=rail_segments,
        ladder_pins=pins,
    )


def _strip_uses_close(uses, runs_by_use, node_by_run_end) -> bool:
    """The uses, in the constraint's order, chain END -> START around the loop.

    A use's runs follow the loop direction, so its start node is the one
    run START that no run of the use ends on, and its end node vice versa.
    """

    ends_of_use = []
    for use in uses:
        starts = [node_by_run_end[(e.id, "START")] for e in runs_by_use[use]]
        ends = [node_by_run_end[(e.id, "END")] for e in runs_by_use[use]]
        open_starts = [node for node in starts if node not in ends]
        open_ends = [node for node in ends if node not in starts]
        if len(open_starts) != 1 or len(open_ends) != 1:
            return False
        ends_of_use.append((open_starts[0], open_ends[0]))
    return all(ends_of_use[i][1] == ends_of_use[(i + 1) % len(uses)][0] for i in range(len(uses)))


def _island_rail_segments(island, runs, lookups) -> tuple[ScaffoldRailSegment, ...]:
    """Cut every family's ScaffoldRail by this island (DD-47 draft loop policy).

    Layer 3 orders the pieces; the island only supplies the cut: its runs and
    the hinges it stitches. A loop opens exactly where the island cuts it.
    """

    family_by_id: dict[str, Any] = {}
    run_ids_by_family: dict[str, set[str]] = {}
    for e in runs:
        family = lookups.family_by_member.get(e.id)
        if family is None:
            continue
        family_by_id[family.id] = family
        run_ids_by_family.setdefault(family.id, set()).add(e.id)
    segments = []
    for family_id in sorted(run_ids_by_family):
        segments.extend(cut_scaffold_rail(
            family_by_id[family_id],
            lookups.rail_endpoints,
            run_ids_by_family[family_id],
            island.stitched_chain_ids,
        ))
    return tuple(segments)


def _lines_from_segments(segments) -> dict[str, str]:
    """Island lines are the pieces of the island's rail cut (plan Slice Q).

    A line id is the family id plus the smallest member id of its piece.
    """

    line_of: dict[str, str] = {}
    for segment in segments:
        members = segment.ordered_member_directional_evidence_ids
        line_id = f"{segment.direction_family_id}@{min(members)}"
        for member in members:
            line_of[member] = line_id
    return line_of


def _rail_signs(segments, line_of, diagnostics) -> dict[str, float]:
    """In-line run signs of an island without a rigid frame (plan Slice Q).

    Every ordered island rail supplies its transported signs; Layer 5 never
    orders a line itself (G0 DD-47). A branched rail, or a loop the island
    leaves closed, stays unsigned with a diagnostic, and its runs add no
    length equations.
    """

    signs: dict[str, float] = {}
    for segment in segments:
        members = segment.ordered_member_directional_evidence_ids
        if not segment.is_ordered:
            diagnostics.append(f"unordered island rail: {line_of[members[0]]} -> unsigned")
            continue
        for member in members:
            signs[member] = float(segment.orientation_sign_by_member[member])
    return signs


def _island_rail_conflicts(segments, line_of, roles, signs, framed: bool) -> tuple[str, ...]:
    """Check the island rails against the island lines and the unfolded frame.

    Island lines are the cut segments, so every line with more than one run is
    exactly one rail segment (a guard). In a framed island an ordered
    rail runs one way along its axis: the rail sign times the frame sign is the
    same for every axis run of the line.
    """

    segment_index_by_member: dict[str, int] = {}
    for index, segment in enumerate(segments):
        for member in segment.ordered_member_directional_evidence_ids:
            segment_index_by_member[member] = index
    members_by_line: dict[str, set[str]] = {}
    for run_id, line_id in line_of.items():
        members_by_line.setdefault(line_id, set()).add(run_id)
    conflicts: list[str] = []
    for line_id, members in sorted(members_by_line.items()):
        if len(members) < 2:
            continue
        indexes = {segment_index_by_member.get(member) for member in members}
        if (
            len(indexes) != 1
            or None in indexes
            or set(segments[next(iter(indexes))].ordered_member_directional_evidence_ids) != members
        ):
            conflicts.append(f"island rail and island line disagree: {line_id}")
            continue
        segment = segments[next(iter(indexes))]
        if not framed or not segment.is_ordered:
            continue
        products = {
            1 if segment.orientation_sign_by_member[member] * signs.get(member, 0) > 0 else -1
            for member in members
            if roles.get(member) in ("AXIS_A", "AXIS_B") and signs.get(member, 0) != 0
        }
        if len(products) > 1:
            conflicts.append(f"island rail runs against the unfolded frame: {line_id}")
    return tuple(conflicts)


def _unfolded_frame(island, assembly, geometry, lookups) -> _IslandFrame | None:
    """Rigid stitch-tree unfolding of an island without curved patches.

    Each stitched hinge rotates the child patch about the hinge Chain by the
    angle between the patch normals, so the child lands in its parent's plane
    (parallel transport along the island's spanning tree). The frame crosses
    only rigid seams (islands.is_rigid_seam, shared with the island tree):
    a straight Chain (the Layer 3 straight-hinge rule), or a join of coplanar
    patches, which needs no rotation. A warped n-gon or a bent hinge between
    non-coplanar patches has no rotation axis; patches behind it stay outside
    the frame. An island with a curved patch has no rigid frame and keeps the
    frame-free derivation.
    """

    patch_ids = tuple(island.patch_ids)
    rigidity = lookups.rigidity
    if not all(patch_id in rigidity.planar_patch_ids for patch_id in patch_ids):
        return None
    rigid_patch_ids = tuple(patch_id for patch_id in patch_ids if patch_id not in rigidity.warped_patch_ids)
    if not rigid_patch_ids:
        return None
    stitched = set(island.stitched_chain_ids)
    tree: dict[str, list[tuple[str, str]]] = {}
    for decision in assembly.decisions:
        if decision.accepted and decision.chain_id in stitched:
            tree.setdefault(decision.first_patch_id, []).append((decision.second_patch_id, decision.chain_id))
            tree.setdefault(decision.second_patch_id, []).append((decision.first_patch_id, decision.chain_id))
    facts = {patch_id: geometry.patch_facts[patch_id] for patch_id in patch_ids}
    root = max(rigid_patch_ids, key=lambda patch_id: (facts[patch_id].area, patch_id))
    rotation = {root: _identity()}
    offset = {root: (0.0, 0.0, 0.0)}
    pending = [root]
    while pending:
        parent = pending.pop(0)
        for child, chain_id in sorted(tree.get(parent, ())):
            if child in rotation or not is_rigid_seam(rigidity, chain_id, parent, child):
                continue
            rotation[child] = unfold_rotation(rigidity, geometry, chain_id, parent, child, rotation[parent])
            hinge = geometry.chain_facts[chain_id].segments[0].start_position
            parent_hinge = _rotate(rotation[parent], hinge)
            child_hinge = _rotate(rotation[child], hinge)
            offset[child] = tuple(parent_hinge[i] + offset[parent][i] - child_hinge[i] for i in range(3))
            pending.append(child)
    return _IslandFrame(rotation, offset, normalize(facts[root].normal))


def _frame_axes(framed, line_of, direction_of, normal):
    """AXIS_A along the longest island line's longest run, AXIS_B = normal x AXIS_A.

    None when no framed run lies on an island line.
    """

    length_by_line: dict[str, float] = {}
    runs_by_line: dict[str, list] = {}
    for e in framed:
        line_id = line_of.get(e.id)
        if line_id is None:
            continue
        length_by_line[line_id] = length_by_line.get(line_id, 0.0) + e.length
        runs_by_line.setdefault(line_id, []).append(e)
    if not length_by_line:
        return None
    seed = sorted(length_by_line, key=lambda line_id: (-length_by_line[line_id], line_id))[0]
    seed_run = max(runs_by_line[seed], key=lambda e: (e.length, e.id))
    axis_a = normalize(direction_of[seed_run.id])
    return axis_a, normalize(cross(normal, axis_a))


def _frame_roles_and_signs(runs, framed, line_of, direction_of, normal, diagnostics, drift=None):
    """Island-line axis roles and run orientation in the unfolded frame.

    AXIS_A follows the longest island line; AXIS_B = normal x AXIS_A keeps the
    island unmirrored. A run's sign says whether it points along or against its
    axis. A line whose framed members disagree is not straight in the island
    frame and degrades to OBLIQUE with a diagnostic. Runs outside the frame
    stay OBLIQUE.
    """

    roles = {e.id: "OBLIQUE" for e in runs}
    signs = {e.id: 1.0 for e in runs}
    axes = _frame_axes(framed, line_of, direction_of, normal)
    if axes is None:
        return roles, signs
    axis_a, axis_b = axes
    runs_by_line: dict[str, list] = {}
    for e in framed:
        if line_of.get(e.id) is not None:
            runs_by_line.setdefault(line_of[e.id], []).append(e)
    for line_id in sorted(runs_by_line):
        members = runs_by_line[line_id]
        member_roles = set()
        jogs = []
        for e in members:
            direction = normalize(direction_of[e.id])
            along_a, along_b = dot(direction, axis_a), dot(direction, axis_b)
            if drift is not None and e.length * min(abs(along_a), abs(along_b)) > drift:
                jogs.append(e)  # a jog: it leaves its axis by more than drift
            elif abs(along_a) >= AXIS_CLASS_MIN_COS:
                member_roles.add("AXIS_A")
                signs[e.id] = 1.0 if along_a > 0.0 else -1.0
            elif abs(along_b) >= AXIS_CLASS_MIN_COS:
                member_roles.add("AXIS_B")
                signs[e.id] = 1.0 if along_b > 0.0 else -1.0
            else:
                member_roles.add("OBLIQUE")
        if len(member_roles) == 1:
            role = next(iter(member_roles))
        elif not member_roles:
            role = "OBLIQUE"  # every member leaves its axis: an oblique line
        else:
            role = "OBLIQUE"
            diagnostics.append(f"island line not straight in the unfolded frame: {line_id} -> OBLIQUE")
        for e in members:
            roles[e.id] = role
        for e in jogs:
            if role != "OBLIQUE":
                diagnostics.append(f"island line jogs in the unfolded frame: {e.id} -> OBLIQUE")
            roles[e.id] = "OBLIQUE"
    return roles, signs


def _frame_extent(frame, runs, position_of_source) -> float:
    """Largest coordinate range of the framed run ends in the unfolded frame."""

    points = []
    for e in runs:
        rotation = frame.rotation_by_patch[str(e.patch_id)]
        offset = frame.offset_by_patch[str(e.patch_id)]
        for source_vertex in (e.start_source_vertex_id, e.end_source_vertex_id):
            rotated = _rotate(rotation, position_of_source[str(source_vertex)])
            points.append(tuple(rotated[i] + offset[i] for i in range(3)))
    if not points:
        return 0.0
    return max(max(point[i] for point in points) - min(point[i] for point in points) for i in range(3))


def _frame_points_by_node(frame, runs, node_by_run_end, position_of_source) -> dict[str, list]:
    """Unfolded frame positions of each solve node, one per framed run end."""

    run_by_id = {e.id: e for e in runs}
    points_by_node: dict[str, list] = {}
    for (run_id, role), node in node_by_run_end.items():
        e = run_by_id.get(run_id)
        if e is None:
            continue
        source_vertex = e.start_source_vertex_id if role == "START" else e.end_source_vertex_id
        rotated = _rotate(frame.rotation_by_patch[str(e.patch_id)], position_of_source[str(source_vertex)])
        offset = frame.offset_by_patch[str(e.patch_id)]
        points_by_node.setdefault(node, []).append(tuple(rotated[i] + offset[i] for i in range(3)))
    return points_by_node


def _frame_coordinates(frame, runs, node_by_run_end, position_of_source, axes):
    """Each framed node's mean unfolded position projected on AXIS_A and AXIS_B.

    The axis solve anchors every equation group to these coordinates, so all
    groups of a framed island share the frame's origin.
    """

    coordinates: dict[str, dict[str, float]] = {"AXIS_A": {}, "AXIS_B": {}}
    for node, points in _frame_points_by_node(frame, runs, node_by_run_end, position_of_source).items():
        mean = tuple(sum(point[i] for point in points) / len(points) for i in range(3))
        for axis_name, axis in zip(("AXIS_A", "AXIS_B"), axes):
            coordinates[axis_name][node] = dot(mean, axis)
    return coordinates


def _node_frame_mismatches(frame, runs, node_by_run_end, position_of_source) -> tuple[str, ...]:
    """Solve nodes whose occurrences sit apart in the rigid unfolded frame."""

    points_by_node = _frame_points_by_node(frame, runs, node_by_run_end, position_of_source)
    points = [point for node_points in points_by_node.values() for point in node_points]
    if not points:
        return ()
    extent = max(
        max(point[i] for point in points) - min(point[i] for point in points)
        for i in range(3)
    )
    tolerance = NODE_FRAME_TOLERANCE * max(extent, 1.0)
    mismatched = []
    for node, node_points in sorted(points_by_node.items()):
        spread = max(
            max(point[i] for point in node_points) - min(point[i] for point in node_points)
            for i in range(3)
        )
        if spread > tolerance:
            mismatched.append(node)
    return tuple(mismatched)


def _run_path(e, geometry):
    """The run's segments walked from its START vertex to its END vertex.

    Each step is (segment length, segment position in the Chain's segment
    order, source vertex reached). None when the segments are not one path.
    """

    chain_facts = geometry.chain_facts.get(e.parent_chain_id)
    if chain_facts is None:
        return None
    # G2 numbers segments densely. Do not rescan a long slit for every short run.
    steps = chain_facts.segments
    if all(0 <= i < len(steps) and steps[i].segment_index == i for i in e.segment_indices):
        position_by_index = {i: i for i in e.segment_indices}
    else:
        position_by_index = {segment.segment_index: i for i, segment in enumerate(steps)}
    if not e.segment_indices or any(index not in position_by_index for index in e.segment_indices):
        return None
    segments = [chain_facts.segments[position_by_index[index]] for index in e.segment_indices]
    current = str(e.start_source_vertex_id)
    if current not in (str(segments[0].start_source_vertex_id), str(segments[0].end_source_vertex_id)):
        segments.reverse()
    path = []
    for segment in segments:
        ends = (str(segment.start_source_vertex_id), str(segment.end_source_vertex_id))
        if current not in ends:
            return None
        current = ends[1] if current == ends[0] else ends[0]
        path.append((segment.length, position_by_index[segment.segment_index], current))
    if current != str(e.end_source_vertex_id):
        return None
    return path


def _node_map(island, runs, relations, lookups, geometry):
    """Occurrence-level solve nodes (DD-37 does the splitting for us).

    Chain-end nodes are the PatchChain's own occurrence vertex ids: plain
    corners naturally share one occurrence across adjacent patch chains,
    while cut/self-seam sides carry distinct occurrences and stay split -
    closed rims therefore never collapse into contradiction cycles.
    Mid-chain nodes distinguish repeated visits on a slit by face fan; stitched chains
    union both sides by source vertex.
    Also returns each run end's own vertex occurrence, the pin identity.
    """

    patch_chain_by_id = lookups.patch_chain_by_id
    source_of_vertex = lookups.source_of_vertex
    raw: dict[tuple[str, str], str] = {}
    vertex_by_run_end: dict[tuple[str, str], str] = {}
    for e in runs:
        pc = patch_chain_by_id[str(e.patch_chain_id)]
        forward = e.orientation_sign == 1
        # Pick the occurrence whose SOURCE vertex matches the evidence end:
        # pc.start/end ordering is not reliably evidence-oriented.
        pc_start_source = source_of_vertex.get(str(pc.start_vertex_id), str(pc.start_vertex_id))
        pc_end_source = source_of_vertex.get(str(pc.end_vertex_id), str(pc.end_vertex_id))
        ambiguous = pc_start_source == pc_end_source
        # A run end is a chain end when it sits on a PatchChain end vertex. The
        # Chain's segment order can start elsewhere: a closed rim cut by a
        # SEAM_SELF starts its segments at an arbitrary ring vertex.
        chain_end_sources = (pc_start_source, pc_end_source)

        def _occurrence_for(source_vertex: str, prefer_start: bool):
            if not ambiguous:
                if source_vertex == pc_start_source:
                    return pc.start_vertex_id
                if source_vertex == pc_end_source:
                    return pc.end_vertex_id
            # Both PatchChain ends sit on one source vertex (a closed rim cut
            # by a SEAM_SELF): the seam side whose face fan holds the face on
            # the run's end edge is the run's own occurrence.
            touching = _faces_at_run_end(e, source_vertex, lookups)
            sides = {
                occurrence
                for occurrence in (pc.start_vertex_id, pc.end_vertex_id)
                if lookups.fan_faces.get((str(e.patch_id), str(occurrence)), frozenset()) & touching
            }
            if len(sides) == 1:
                return next(iter(sides))
            return pc.start_vertex_id if prefer_start == forward else pc.end_vertex_id

        for role, source_vertex, prefer_start in (
            ("START", str(e.start_source_vertex_id), True),
            ("END", str(e.end_source_vertex_id), False),
        ):
            if source_vertex in chain_end_sources:
                occurrence = _occurrence_for(source_vertex, prefer_start)
                node = f"occ:{occurrence}:pc:{e.patch_chain_id}"
            else:
                # A slit can walk the SAME edge twice within one use. Only the
                # segment on this visit identifies its face and hence its fan.
                touching = _faces_at_run_end(e, source_vertex, lookups)
                candidates = lookups.fan_vertices.get((str(e.patch_id), source_vertex), ())
                split = len(touching) > 1
                if split:
                    side = geometry.patch_chain_facts.get(e.patch_chain_id)
                    path = _run_path(e, geometry)
                    index = path[0 if prefer_start else -1][1] if path else None
                    faces = side.segment_side_face_ids if side else ()
                    face = faces[index] if index is not None and index < len(faces) else None
                    touching = touching & {str(face)} if face is not None else frozenset()
                occurrences = [
                    vertex for vertex in candidates
                    if lookups.fan_faces[str(e.patch_id), vertex] & touching
                ]
                occurrence = occurrences[0] if len(occurrences) == 1 else None
                visit = f":occ:{occurrence}" if split and len(candidates) > 1 else ""
                node = f"mid:{source_vertex}{visit}:pc:{e.patch_chain_id}"
            if occurrence is not None:
                vertex_by_run_end[(e.id, role)] = str(occurrence)
            else:
                node = f"unresolved:{e.id}:{role}"
            raw[(e.id, role)] = node

    parents: dict[str, str] = {}

    def find(item: str) -> str:
        parents.setdefault(item, item)
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parents[max(ra, rb)] = min(ra, rb)

    for node in raw.values():
        parents.setdefault(node, node)

    island_patch_set = set(island.patch_ids)
    # Within a loop, adjacent patch chains share their corner occurrence.
    for corner in relations.loop_corners:
        if str(corner.patch_id) not in island_patch_set:
            continue
        union(
            f"occ:{corner.vertex_id}:pc:{corner.previous_patch_chain_id}",
            f"occ:{corner.vertex_id}:pc:{corner.next_patch_chain_id}",
        )

    stitched = set(island.stitched_chain_ids)
    uses_by_chain: dict[str, list] = {}
    for pc in patch_chain_by_id.values():
        if str(pc.chain_id) in stitched and str(pc.patch_id) in island_patch_set:
            uses_by_chain.setdefault(str(pc.chain_id), []).append(pc)
    for uses in uses_by_chain.values():
        if len(uses) != 2:
            continue
        first, second = uses
        for end_a in (first.start_vertex_id, first.end_vertex_id):
            source_a = source_of_vertex.get(str(end_a), str(end_a))
            for end_b in (second.start_vertex_id, second.end_vertex_id):
                if source_of_vertex.get(str(end_b), str(end_b)) == source_a:
                    union(f"occ:{end_a}:pc:{first.id}", f"occ:{end_b}:pc:{second.id}")
        mids_by_source: dict[str, list[str]] = {}
        for node in raw.values():
            if node.startswith("mid:") and (node.endswith(f"pc:{first.id}") or node.endswith(f"pc:{second.id}")):
                mids_by_source.setdefault(node.split(":")[1], []).append(node)
        for nodes in mids_by_source.values():
            for node in nodes[1:]:
                union(nodes[0], node)

    return {key: find(node) for key, node in raw.items()}, vertex_by_run_end


def _faces_at_run_end(e, source_vertex: str, lookups) -> frozenset:
    """Source faces on the run's own edges at one of its end vertices."""

    faces: set[str] = set()
    for edge_id in e.source_edge_ids:
        if source_vertex in lookups.vertices_of_edge.get(str(edge_id), frozenset()):
            faces.update(lookups.faces_of_edge.get(str(edge_id), frozenset()))
    return frozenset(faces)
