"""
Layer: pipeline

Rules:
- Resolve the user's cut against the full mesh, by physical Chain.
- Run G5 on the wall faces only. Keep the full pass 3 classification and
  directives, replacing just the requested seam with an explicit SPLIT.
- Never edit source marks or force G5 to accept a stitch.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from math import cos, isclose, isfinite, radians
from typing import Iterable

from scaffold_core.core.diagnostics import DiagnosticSeverity
from scaffold_core.ids import ChainId, PatchId, SourceEdgeId
from scaffold_core.layer_0_source.snapshot import SourceMeshSnapshot
from scaffold_core.layer_1_topology.build import selected_edge_incidence
from scaffold_core.layer_2_geometry.measures import EPSILON, dot, normalize
from scaffold_core.layer_5_runtime.islands import is_rigid_seam, seam_rigidity
from scaffold_core.layer_5_runtime.pins import SolveResult, run_skeleton_solve
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features, run_pass_3_filters
from scaffold_core.user_filters.model import FilterOptions, PatchClass, SeamDirective, SeamDirectiveKind

_MIN_VERTICAL_COS = cos(radians(5))


@dataclass(frozen=True)
class WallCutPlan:
    context: PipelineContext
    chain_id: ChainId
    wall_patch_ids: frozenset[PatchId]
    wall_chain_ids: frozenset[ChainId]
    result: SolveResult


def _structure(source):
    context = run_pass_2_features(run_pass_1_relations(run_pass_0(source)))
    if context.diagnostics.has_blocking:
        raise ValueError("WALL_CUT_INVALID_STRUCTURE")
    return context


def _selected_chain(topology, edges):
    matches = [chain for chain in topology.chains.values() if not edges.isdisjoint(chain.source_edge_ids)]
    if len(matches) > 1:
        raise ValueError("WALL_CUT_MULTIPLE_CHAINS")
    if not matches or not edges.issubset(matches[0].source_edge_ids):
        raise ValueError("WALL_CUT_NOT_A_CHAIN")
    return matches[0].id


def _wall_cycle(context, chain_id):
    walls = {r.patch_id for r in context.filter_snapshot.patch_classes if r.patch_class is PatchClass.VERTICAL}
    cuts = {d.chain_id for d in context.filter_snapshot.directives if d.kind is SeamDirectiveKind.SPLIT}
    neighbours = defaultdict(list)
    selected = []
    for seam in context.relation_snapshot.patch_adjacencies.values():
        a, b = seam.first_patch_id, seam.second_patch_id
        if a != b and a in walls and b in walls and seam.chain_id not in cuts:
            neighbours[a].append((seam.chain_id, b))
            neighbours[b].append((seam.chain_id, a))
            if seam.chain_id == chain_id:
                selected.append(seam)
    if len(selected) != 1:
        raise ValueError("WALL_CUT_NOT_BETWEEN_WALLS")

    # Count Chains, not distinct neighbours: two curved walls may share two seams.
    patches, chains = set(), set()
    pending = [selected[0].first_patch_id]
    while pending:
        patch = pending.pop()
        if patch in patches:
            continue
        patches.add(patch)
        for cid, other in neighbours[patch]:
            chains.add(cid)
            pending.append(other)
    # A connected multigraph with |E| = |V| has exactly one cycle. Removing
    # a leaf seam would strand its branch, whereas opening the cycle leaves
    # a tree with no further cuts. Keep the leaves in the solve and record.
    if len(chains) != len(patches):
        raise ValueError("WALL_CUT_NOT_A_CLOSED_BELT")
    degree = {p: len(neighbours[p]) for p in patches}
    leaves = [p for p in patches if degree[p] == 1]
    cycle = chains.copy()
    while leaves:
        for cid, other in neighbours[leaves.pop()]:
            if cid in cycle:
                cycle.remove(cid)
                degree[other] -= 1
                if degree[other] == 1:
                    leaves.append(other)
    if chain_id not in cycle:
        raise ValueError("WALL_CUT_NOT_ON_CYCLE")
    return selected[0], frozenset(patches), frozenset(chains), cycle


def _check_rims(context, faces, cycle, chi):
    # Cancel opposite face walks on each interior edge. A twisted strip also
    # has a cycle of patches and Euler characteristic zero.
    boundary = {}
    for face in faces.values():
        corners = face.vertex_ids
        for i, eid in enumerate(face.edge_ids):
            a, b = corners[i], corners[(i + 1) % len(corners)]
            if eid not in boundary:
                boundary[eid] = (a, b)
            elif boundary.pop(eid) != (b, a):
                raise ValueError("WALL_CUT_INCONSISTENT_WINDING")

    # Exactly one incoming and one outgoing edge at each rim vertex makes
    # the successor map a permutation, with one disjoint cycle per rim.
    following = dict(boundary.values())
    if len(following) != len(boundary) or following.keys() != set(following.values()):
        raise ValueError("WALL_CUT_AMBIGUOUS_RIM")
    rim_by_vertex = {}
    while following:
        start = vertex = next(iter(following))
        while vertex in following:
            rim_by_vertex[vertex] = start
            vertex = following.pop(vertex)
    # Two main rims and zero or more openings on an orientable genus-zero
    # surface. The cycle seams must all span the same ordered pair of rims.
    rim_count = len(set(rim_by_vertex.values()))
    if rim_count < 2 or chi != 2 - rim_count:
        raise ValueError("WALL_CUT_AMBIGUOUS_RIM")

    up = normalize(context.filter_snapshot.options.world_up)
    spans = set()
    for cid in cycle:
        facts = context.geometry_facts.chain_facts[cid]
        sign = 1 if dot(facts.chord_direction, up) > 0 else -1
        if not facts.segments or not all(sign * dot(s.direction, up) >= _MIN_VERTICAL_COS for s in facts.segments):
            raise ValueError("WALL_CUT_CHAIN_NOT_VERTICAL")
        path = facts.source_vertex_run
        bottom, top = rim_by_vertex.get(path[0]), rim_by_vertex.get(path[-1])
        if (bottom is None or top is None or bottom == top or any(v in rim_by_vertex for v in path[1:-1])):
            raise ValueError("WALL_CUT_CHAIN_NOT_ACROSS_BELT")
        spans.add((bottom, top) if sign > 0 else (top, bottom))
    if len(spans) != 1:
        raise ValueError("WALL_CUT_AMBIGUOUS_RIM")


def _local_context(context, seam, patches, chains, cycle):
    source, topology = context.source_snapshot, context.topology_snapshot
    owners = {fid: pid for pid in patches for fid in topology.patches[pid].source_face_ids}
    face_ids = tuple(fid for fid in source.selected_face_ids if fid in owners)
    faces = {fid: source.faces[fid] for fid in face_ids}
    edges = {eid: source.edges[eid] for face in faces.values() for eid in face.edge_ids}
    vertices = {vid: source.vertices[vid] for face in faces.values() for vid in face.vertex_ids}
    # Check full incidence before local selection could hide a third face.
    incidence = selected_edge_incidence(source, tuple(source.selected_face_ids))
    if any(len(incidence[e]) > 2 for e in edges):
        raise ValueError("WALL_CUT_NOT_A_CLOSED_BELT")
    _check_rims(context, faces, cycle, len(vertices) - len(edges) + len(faces))

    # G5's overlap tolerance uses the extent of all source vertices.
    local = _structure(replace(
        source, faces=faces, edges=edges, vertices=vertices, selected_face_ids=face_ids,
        marks=tuple(m for m in source.marks if m.target_id in edges), checksum=None,
    ))
    if any(d.severity is DiagnosticSeverity.DEGRADED for d in local.geometry_facts.diagnostics):
        raise ValueError("WALL_CUT_DEGRADED_GEOMETRY")
    model = local.topology_snapshot
    if ({fid: p.id for p in model.patches.values() for fid in p.source_face_ids} != owners
            or any(cid not in model.chains or model.chains[cid].source_edge_ids != topology.chains[cid].source_edge_ids
                   for cid in chains)):
        raise ValueError("WALL_CUT_STRUCTURE_CHANGED")

    # The rigid gate checks overlap. Equality in the triangle inequality for
    # area vectors also rules out warped jambs within its normal tolerance.
    branches = chains - cycle
    if branches:
        rigidity = seam_rigidity(local)
        for a in local.relation_snapshot.patch_adjacencies.values():
            if a.chain_id not in branches:
                continue
            pair = (a.first_patch_id, a.second_patch_id)
            facts = (local.geometry_facts.patch_facts[pid] for pid in pair)
            if not is_rigid_seam(rigidity, a.chain_id, *pair) or any(
                not isclose(p.area_vector_length, p.area, rel_tol=EPSILON) for p in facts
            ):
                raise ValueError("WALL_CUT_BRANCH_NOT_RIGID")

    filters = context.filter_snapshot
    # The selection turns seams to caps into borders. Retain every DD-55 cut
    # to an outside patch, and verify them against the original face incidence.
    rim = {d.chain_id for d in filters.directives if d.kind is SeamDirectiveKind.SPLIT
           and (d.first_patch_id in patches) != (d.second_patch_id in patches)}
    if {eid for cid in rim for eid in topology.chains[cid].source_edge_ids} != {
        eid for eid in edges if any(fid not in owners for fid in incidence[eid])
    }:
        raise ValueError("WALL_CUT_AMBIGUOUS_RIM")
    split = SeamDirective(seam.chain_id, seam.first_patch_id, seam.second_patch_id, SeamDirectiveKind.SPLIT,
                          "user-selected wall cut")
    directives = tuple(d for d in filters.directives if d.chain_id in chains and d.chain_id != seam.chain_id)
    return replace(local, filter_snapshot=replace(filters, directives=(*directives, split))), rim


def _validate(result, chain, patches, chains):
    if (len(result.assembly.islands) != 1 or set(result.assembly.islands[0].patch_ids) != patches
            or result.stitched_chain_ids != chains - {chain.id}
            or result.uv_cut_chain_ids != (chain.id,)
            or result.uv_cut_source_edge_ids != set(chain.source_edge_ids)):
        raise ValueError("WALL_CUT_STITCH_REFUSED")
    if (result.axis_parallel_violations or result.seam_length_mismatches or result.node_frame_mismatches
            or result.rail_frame_conflicts or not isfinite(result.residual_max)
            or any(axis.contradiction_by_run for s in result.skeletons for axis in (s.axis_a, s.axis_b))
            or not result.vertices or any(not all(map(isfinite, v.uv)) for v in result.vertices)):
        raise ValueError("WALL_CUT_SOLVE_CONFLICT")


def plan_wall_cut(
    source: SourceMeshSnapshot,
    edge_ids: Iterable[SourceEdgeId],
    *,
    world_up: tuple[float, float, float] = (0.0, 0.0, 1.0),
) -> WallCutPlan:
    """Open one closed wall belt along the entire Chain containing the selected edges."""
    if (not source.faces or set(source.selected_face_ids) != source.faces.keys()
            or len(source.selected_face_ids) != len(source.faces)):
        raise ValueError("WALL_CUT_FULL_MESH_REQUIRED")
    edges = frozenset(edge_ids)
    if not edges or not edges.issubset(source.edges):
        raise ValueError("WALL_CUT_INVALID_SELECTION")
    if not world_up or len(world_up) != 3 or not all(map(isfinite, world_up)) or not any(normalize(world_up)):
        raise ValueError("WALL_CUT_INVALID_UP")
    context = run_pass_3_filters(_structure(source), FilterOptions(world_up=world_up))
    topology = context.topology_snapshot
    cid = _selected_chain(topology, edges)
    seam, patches, chains, cycle = _wall_cycle(context, cid)
    local, rim = _local_context(context, seam, patches, chains, cycle)
    result = run_skeleton_solve(local, developable_cut=cid)
    _validate(result, topology.chains[cid], patches, chains)

    cuts = rim | {cid}
    result = replace(result, uv_cut_chain_ids=tuple(sorted(cuts)), uv_cut_source_edge_ids=frozenset(
        edge for cut in cuts for edge in topology.chains[cut].source_edge_ids
    ))
    return WallCutPlan(context, cid, patches, chains, result)
