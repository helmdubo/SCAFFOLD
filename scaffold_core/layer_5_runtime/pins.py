"""
Layer: 5 - Runtime

Rules:
- Assemble the pinned UV skeleton output model and validation invariants.
- Entry point run_skeleton_solve orchestrates islands -> skeleton -> pins.
- Only a local wall cut may use a certified strip development. Its
  non-straight bridge stations keep their measured two-axis displacements.
- Vertices without both axis coordinates stay unpinned (conformal fabric).
- Stations: every inner source vertex of an axis run whose two ends have a
  UV is pinned on the straight UV segment between them, at its arc-length
  fraction along the run. Its identity is its occurrence on the run's own
  patch side; a run-end pin is never overridden. The runs of a strip's
  free ends (skeleton.fill_run_ids) get no stations.
- A ladder island (a STRAIGHT_LADDER constraint) pins every boundary vertex
  occurrence at the place its constraint gives it; it has no stations.
- A ladder strip kept together in its quilt (quilt_ladders.py) pins each
  free-rail vertex, after the stations, at its profile-line partner's place
  along the rail and on the line between its rail's corners across; a
  vertex whose partner has no pin is left unpinned (counted). A run-end pin
  is never moved.
- The result names the UV cut set (plan Slice AH): the stitched seams and
  the Chains and source edges that stay cuts, so a writer can lay each
  quilt as one chart without changing the user's seams.
- Invariants are validation outputs, never silently relaxed (G5a).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from scaffold_core.layer_5_runtime.constraints import IslandConstraints, Station, island_constraints
from scaffold_core.layer_5_runtime.islands import IslandAssembly, QuiltTopology, build_islands, compile_quilt_topology
from scaffold_core.layer_5_runtime.quilt_ladders import tie_free_rails
from scaffold_core.layer_5_runtime.skeleton import LADDER_LAYOUT, STRIP_LAYOUT, IslandSkeleton, _run_path, build_island_skeletons
from scaffold_core.layer_5_runtime.structural_rows import align_rows
from scaffold_core.layer_5_runtime.strip_development import DEVELOPED_FRAME, certified_pins, develop_strip

ISLAND_MARGIN = 0.25  # LEVEL_B_PLACEHOLDER: naive island offsets; packing is Layer 4/5 policy.
AXIS_PARALLEL_TOLERANCE = 1e-5


@dataclass(frozen=True)
class PinnedVertex:
    source_vertex_id: str
    island_id: str
    patch_id: str
    uv: tuple[float, float]
    pinned: bool
    vertex_id: str  # own topology occurrence (DD-37): seam sides differ


@dataclass(frozen=True)
class SolveResult:
    assembly: IslandAssembly
    skeletons: tuple[IslandSkeleton, ...]
    vertices: tuple[PinnedVertex, ...]
    residual_max: float
    axis_parallel_violations: tuple[str, ...]
    seam_length_mismatches: tuple[str, ...]
    diagnostics: tuple[str, ...]
    patch_by_source_face: Mapping[str, str] = field(default_factory=dict)
    node_frame_mismatches: tuple[str, ...] = ()
    vertex_by_face_corner: Mapping[tuple[str, str], str] = field(default_factory=dict)
    rail_frame_conflicts: tuple[str, ...] = ()
    # The UV cut set as data (plan Slice AH): the stitched (tree) seams lie
    # inside one quilt and are not cuts; every other Chain shared by two
    # patch uses is a cut, and so are the source edges listed here.
    stitched_chain_ids: frozenset[str] = frozenset()
    uv_cut_chain_ids: tuple[str, ...] = ()
    uv_cut_source_edge_ids: frozenset[str] = frozenset()
    row_diagnostics: tuple[str, ...] = ()
    # Provenance can differ for an already satisfied row with identical UVs.
    constraints: tuple[IslandConstraints, ...] = field(default=(), compare=False)


def retain_quilt_spines(result: SolveResult, island_ids: frozenset[str]) -> SolveResult:
    """Conformal transfer only. Keep the strongest solved line's run ends.

    Use the skeleton's own lines, never a bucket of equal UV coordinates.
    Interior stations have no run identity in the transfer and go to the fill.
    The solve, its diagnostics and the cut set remain available unchanged.
    """
    if not island_ids or result.axis_parallel_violations or result.seam_length_mismatches:
        raise ValueError("BEVEL_JOIN_NO_SPINE")
    skeletons = {s.island_id: s for s in result.skeletons}
    pins = defaultdict(list)
    for pin in result.vertices:
        if pin.island_id in island_ids:
            pins[pin.island_id].append(pin)
    keep = set()
    notes = []
    for island in sorted(island_ids):
        sk = skeletons.get(island)
        if (sk is None or sk.frame in (LADDER_LAYOUT, STRIP_LAYOUT)
                or sk.ladder_pins or sk.ladder_ties or sk.quilt_ladder_by_patch
                or sk.fill_run_ids or sk.node_frame_mismatches or sk.rail_frame_conflicts):
            raise ValueError(f"BEVEL_JOIN_NO_SPINE {island}")
        by_vertex = defaultdict(set)
        for pin in pins[island]:
            by_vertex[pin.vertex_id].add(pin)
        lines = defaultdict(set)
        for run, line in sk.line_by_run.items():
            role = sk.axis_role_by_run.get(run)
            if role not in ("AXIS_A", "AXIS_B"):
                continue
            ends = [by_vertex.get(sk.vertex_by_run_end.get((run, end))) for end in ("START", "END")]
            # A cut can expose the same vertex on distinct sides of the quilt.
            if all(side and len({p.uv for p in side}) == 1 for side in ends):
                lines[role, line].update(*ends)
        scores = {}
        for (role, line), group in lines.items():
            axis = 0 if role == "AXIS_A" else 1
            if len({p.uv[1 - axis] for p in group}) != 1:
                continue
            along = {p.uv[axis] for p in group}
            if len(along) >= 2:
                scores[role, line] = (max(along) - min(along), len(along))
        if not scores:
            raise ValueError(f"BEVEL_JOIN_NO_SPINE {island}")
        key = max(scores, key=lambda k: (scores[k], k))
        retained = lines[key]
        if len(retained) == len(pins[island]):
            raise ValueError(f"BEVEL_JOIN_NO_SPINE {island}")
        keep.update(retained)
        notes.append(f"BEVEL_JOIN_RETAINED_SPINE {island} {key[0]} {key[1]} {len(retained)}/{len(pins[island])}")
    vertices = tuple(p for p in result.vertices if p.island_id not in island_ids or p in keep)
    return replace(result, vertices=vertices, diagnostics=result.diagnostics + tuple(notes))


def run_skeleton_solve(context: Any, *, structural_rows: bool = False, developable_cut: str | None = None) -> SolveResult:
    """G5a entry point: islands -> selection-wide skeleton -> pinned UVs."""

    assembly = build_islands(context)
    if developable_cut is not None and not structural_rows:
        proof = develop_strip(context, assembly, developable_cut)
        if proof is not None:
            candidate, chart = proof
            topology = compile_quilt_topology(context.topology_snapshot, candidate)
            solved = _solve_assembly(context, topology, structural_rows, development=chart)
            if certified_pins(context, solved, chart, developable_cut):
                return solved
    topology = compile_quilt_topology(context.topology_snapshot, assembly)
    return solve_quilt_topology(context, topology, structural_rows=structural_rows)


def solve_quilt_topology(context: Any, topology: QuiltTopology, *, structural_rows: bool = False) -> SolveResult:
    """Lay out exactly the selected quilts, retaining their assembly and cut sets."""
    return _solve_assembly(context, topology, structural_rows)


def _solve_assembly(context, topology: QuiltTopology, structural_rows, *, development=None):
    assembly = topology.assembly
    relations = context.relation_snapshot
    evidence_by_id = {e.id: e for e in relations.patch_chain_directional_evidence}
    constraints: list[IslandConstraints] = []
    vertices: list[PinnedVertex] = []
    violations: list[str] = []
    diagnostics: list[str] = []
    residual_max = 0.0
    offset_u = 0.0
    # (face, source vertex) -> the corner's own occurrence, from the Layer 2
    # patch-side face fans: each seam side has its own fan.
    vertex_by_face_corner = {
        (str(face_id), str(fan.source_vertex_id)): str(fan.vertex_id)
        for fan in context.geometry_facts.local_face_fan_facts.values()
        for face_id in fan.source_face_ids
    }
    row_diagnostics = []

    def solve_rows(skeleton, runs, lookups, frame, drift):
        nodes = skeleton.axis_a.coordinate_by_node.keys() & skeleton.axis_b.coordinate_by_node.keys()
        stations = _stations_by_run(skeleton, evidence_by_id, context.geometry_facts, vertex_by_face_corner)
        sites = _station_sites(skeleton, stations, nodes)
        return align_rows(context, skeleton, runs, lookups, frame, drift, sites, vertex_by_face_corner, row_diagnostics)

    skeletons = build_island_skeletons(
        context, assembly, row_solver=solve_rows if structural_rows else None, development=development
    )
    for skeleton in skeletons:
        residual_max = max(residual_max, skeleton.axis_a.residual_max, skeleton.axis_b.residual_max)
        diagnostics.extend(skeleton.diagnostics)
        stations = _stations_by_run(
            skeleton, evidence_by_id, context.geometry_facts, vertex_by_face_corner, development=development
        )
        snapshot = island_constraints(skeleton, evidence_by_id, stations)
        applied_ladder_keys = []
        island_vertices, island_violations, width = _island_vertices(
            skeleton, evidence_by_id, offset_u, context.geometry_facts, vertex_by_face_corner, diagnostics, stations,
            applied_ladder_keys=applied_ladder_keys,
        )
        if applied_ladder_keys:
            snapshot = replace(snapshot, applied_ladder_keys=tuple(sorted(applied_ladder_keys)))
        constraints.append(snapshot)
        vertices.extend(island_vertices)
        violations.extend(island_violations)
        offset_u += width + ISLAND_MARGIN
    seam_mismatches = _seam_length_mismatches(context, assembly, evidence_by_id)
    patch_by_source_face = {
        str(face_id): str(patch_id)
        for patch_id, patch in context.topology_snapshot.patches.items()
        for face_id in patch.source_face_ids
    }
    return SolveResult(
        assembly=assembly,
        patch_by_source_face=patch_by_source_face,
        skeletons=tuple(skeletons),
        constraints=tuple(constraints),
        vertices=tuple(vertices),
        residual_max=residual_max,
        axis_parallel_violations=tuple(violations),
        seam_length_mismatches=tuple(seam_mismatches),
        diagnostics=tuple(diagnostics),
        row_diagnostics=tuple(row_diagnostics),
        node_frame_mismatches=tuple(
            f"{skeleton.island_id}:{node}"
            for skeleton in skeletons
            for node in skeleton.node_frame_mismatches
        ),
        vertex_by_face_corner=vertex_by_face_corner,
        rail_frame_conflicts=tuple(
            f"{skeleton.island_id}:{conflict}"
            for skeleton in skeletons
            for conflict in skeleton.rail_frame_conflicts
        ),
        stitched_chain_ids=topology.stitched_chain_ids,
        uv_cut_chain_ids=topology.uv_cut_chain_ids,
        uv_cut_source_edge_ids=topology.uv_cut_source_edge_ids,
    )


def _island_vertices(
    skeleton, evidence_by_id, offset_u, geometry, vertex_by_face_corner, diagnostics, stations=None,
    *, applied_ladder_keys=None,
):
    a_coords = skeleton.axis_a.coordinate_by_node
    b_coords = skeleton.axis_b.coordinate_by_node
    uv_by_node: dict[str, tuple[float, float]] = {}
    for node in set(a_coords) | set(b_coords):
        a = a_coords.get(node)
        b = b_coords.get(node)
        if a is not None and b is not None:
            uv_by_node[node] = (a, b)
    violations: list[str] = []
    vertices: dict[str, PinnedVertex] = {}
    min_u = min((uv[0] for uv in uv_by_node.values()), default=0.0)
    for (evidence_id, role), node in skeleton.node_by_run_end.items():
        uv = uv_by_node.get(node)
        vertex_id = skeleton.vertex_by_run_end.get((evidence_id, role))
        if uv is None or vertex_id is None:
            continue
        evidence = evidence_by_id[evidence_id]
        source_vertex = str(evidence.start_source_vertex_id if role == "START" else evidence.end_source_vertex_id)
        shifted = (uv[0] - min_u + offset_u, uv[1])
        # Keyed per vertex occurrence so both sides of a seam keep their own UV.
        vertices[(vertex_id, str(evidence.patch_id))] = PinnedVertex(
            source_vertex_id=source_vertex,
            island_id=skeleton.island_id,
            patch_id=str(evidence.patch_id),
            uv=shifted,
            pinned=True,
            vertex_id=vertex_id,
        )
    # A ladder island pins every boundary vertex where its constraint places
    # it, so no station is derived from arc length there.
    for (vertex_id, patch_id), (source_vertex, uv) in skeleton.ladder_pins.items():
        vertices[(vertex_id, patch_id)] = PinnedVertex(
            source_vertex_id=source_vertex,
            island_id=skeleton.island_id,
            patch_id=patch_id,
            uv=(uv[0] - min_u + offset_u, uv[1]),
            pinned=True,
            vertex_id=vertex_id,
        )
    run_end_keys = frozenset(vertices)
    skipped = _station_pins(
        skeleton, evidence_by_id, uv_by_node, geometry, vertex_by_face_corner, vertices, min_u - offset_u, stations
    )
    if skipped:
        diagnostics.append(
            f"{skeleton.island_id}: {skipped} station vertices without one occurrence on their side -> unpinned"
        )
    # A ladder strip kept together in its quilt: its free rail follows its profile lines.
    placed, cleared, untied = tie_free_rails(
        skeleton.ladder_ties, {key: vertex.uv for key, vertex in vertices.items()}, run_end_keys
    )
    for key in cleared:
        vertices.pop(key, None)
    for key, (source_vertex, uv) in placed.items():
        vertices[key] = PinnedVertex(source_vertex, skeleton.island_id, key[1], uv, True, key[0])
    if applied_ladder_keys is not None:
        applied_ladder_keys.extend(placed)
    if untied:
        diagnostics.append(
            f"{skeleton.island_id}: {untied} ladder rail vertices without a pinned profile partner -> unpinned"
        )
    for evidence_id, role_name in skeleton.axis_role_by_run.items():
        if role_name not in ("AXIS_A", "AXIS_B"):
            continue
        start = uv_by_node.get(skeleton.node_by_run_end[(evidence_id, "START")])
        end = uv_by_node.get(skeleton.node_by_run_end[(evidence_id, "END")])
        if start is None or end is None:
            continue
        cross_delta = abs(end[1] - start[1]) if role_name == "AXIS_A" else abs(end[0] - start[0])
        if cross_delta > AXIS_PARALLEL_TOLERANCE:
            violations.append(f"{evidence_id}:{role_name}:{cross_delta:.6f}")
    width = max((uv[0] for uv in uv_by_node.values()), default=0.0) - min_u
    return tuple(vertices.values()), violations, width


def _station_pins(skeleton, evidence_by_id, uv_by_node, geometry, vertex_by_face_corner, vertices, shift_u, stations=None):
    """Pin the inner vertices of axis runs or developed bridges with solved ends.

    An axis station divides the straight UV segment between the run's end nodes in
    proportion to arc length along the run (its segment lengths). Its pin is
    the station vertex's occurrence on this run's patch side, read through
    the Layer 2 side faces of its two run segments; a vertex without exactly
    one such occurrence is skipped and counted. Existing pins (run ends, or a
    station placed before) are never overridden. Returns the skipped count.
    """

    skipped = 0
    if stations is None:
        stations = _stations_by_run(skeleton, evidence_by_id, geometry, vertex_by_face_corner)
    for site in _station_sites(skeleton, stations, uv_by_node, with_station=True):
        if site is None:
            skipped += 1
            continue
        key, vertex, start_node, end_node, station = site
        if key in vertices:
            continue
        start_uv, end_uv = uv_by_node[start_node], uv_by_node[end_node]
        du, dv = station.bridge_offset or (
            station.fraction * (end_uv[0] - start_uv[0]), station.fraction * (end_uv[1] - start_uv[1])
        )
        vertices[key] = PinnedVertex(
            source_vertex_id=vertex,
            island_id=skeleton.island_id,
            patch_id=key[1],
            uv=(start_uv[0] + du - shift_u, start_uv[1] + dv),
            pinned=True,
            vertex_id=key[0],
        )
    return skipped


def _station_sites(skeleton, stations, nodes, *, with_station=False):
    """Only the sites with both ends solved can feed row alignment and pins."""

    for run_id, sites in stations.items():
        start = skeleton.node_by_run_end[run_id, "START"]
        end = skeleton.node_by_run_end[run_id, "END"]
        if start in nodes and end in nodes:
            for site in sites:
                if site is None:
                    yield None
                else:
                    value = site if with_station else site.fraction
                    yield (site.vertex_id, site.patch_id), site.source_vertex_id, start, end, value


def _stations_by_run(skeleton, evidence_by_id, geometry, vertex_by_face_corner, *, development=None):
    """One source of ordered occurrences and arc fractions, including partially solved runs."""

    stations = {}
    for evidence_id in sorted(skeleton.axis_role_by_run):
        if skeleton.frame != DEVELOPED_FRAME and skeleton.axis_role_by_run[evidence_id] not in ("AXIS_A", "AXIS_B"):
            continue
        if evidence_id in skeleton.fill_run_ids:
            continue  # a free strip end is left to the fill
        start_node = skeleton.node_by_run_end[(evidence_id, "START")]
        end_node = skeleton.node_by_run_end[(evidence_id, "END")]
        if start_node == end_node:
            continue  # a ring: every station would collapse onto its one node
        e = evidence_by_id[evidence_id]
        if len(e.segment_indices) < 2:
            continue
        path = _run_path(e, geometry)
        if path is None:
            stations[evidence_id] = (None,) * (len(e.segment_indices) - 1)
            continue
        sites = []
        side_faces = geometry.patch_chain_facts[e.patch_chain_id].segment_side_face_ids
        total = sum(segment_length for segment_length, _position, _vertex in path)
        walked = 0.0
        for (segment_length, position, vertex), (_length, next_position, _next) in zip(path, path[1:]):
            walked += segment_length
            occurrences = {
                vertex_by_face_corner.get((str(side_faces[index]), vertex))
                for index in (position, next_position)
                if index < len(side_faces) and side_faces[index] is not None
            } - {None}
            if len(occurrences) != 1 or total <= 0.0:
                sites.append(None)
                continue
            offset = None
            if development is not None:
                a = development[e.patch_id, e.start_source_vertex_id]
                b = development[e.patch_id, vertex]
                offset = b[0] - a[0], b[1] - a[1]
            sites.append(Station(str(e.patch_id), next(iter(occurrences)), vertex, walked / total, offset))
        stations[evidence_id] = tuple(sites)
    return stations


def _seam_length_mismatches(context, assembly, evidence_by_id):
    relations = context.relation_snapshot
    topology = context.topology_snapshot
    mismatches: list[str] = []
    self_seams = {
        str(junction.matched_chain_id)
        for junction in relations.scaffold_junctions
        if junction.kind.value == "SELF_SEAM" and junction.matched_chain_id is not None
    }
    length_by_patch_chain: dict[str, float] = {}
    for evidence in evidence_by_id.values():
        key = str(evidence.patch_chain_id)
        length_by_patch_chain[key] = length_by_patch_chain.get(key, 0.0) + evidence.length
    patch_chain_ids_by_chain: dict[str, list[str]] = {}
    for pc in topology.patch_chains.values():
        patch_chain_ids_by_chain.setdefault(str(pc.chain_id), []).append(str(pc.id))
    for chain_id in sorted(self_seams):
        lengths = [
            length_by_patch_chain.get(patch_chain_id, 0.0)
            for patch_chain_id in patch_chain_ids_by_chain.get(chain_id, ())
        ]
        if len(lengths) == 2 and abs(lengths[0] - lengths[1]) > AXIS_PARALLEL_TOLERANCE:
            mismatches.append(f"{chain_id}:{lengths[0]:.6f}!={lengths[1]:.6f}")
    return mismatches
