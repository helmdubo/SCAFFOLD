"""
Layer: 5 - Runtime

Rules:
- A requested wall cut may open one closed row of quads into a single frame.
- Only the inability to transport the rigid frame admits this second proof.
  The original tree, its refusals and all user directives remain immutable.
- Prove both tessellations on every face before accepting the replacement
  tree and again on the pins produced by the ordinary axis equations.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from math import dist, isfinite

from scaffold_core.layer_2_geometry.measures import cross, dot, length, subtract
from scaffold_core.layer_5_runtime.axis_solve import RESIDUAL_TOLERANCE
from scaffold_core.layer_5_runtime.islands import (
    STITCH_FRAME_BARRIER, STITCH_SPLIT_BY_FILTER_PREFIX, Island, IslandAssembly,
)
from scaffold_core.layer_5_runtime.uv_quality import measure_uv_quality

DEVELOPED_FRAME = "DEVELOPED_STRIP"


def _third(a, b, c, u, v):
    """The positively wound third corner in the frame of a -> b."""
    x, y = subtract(b, a), subtract(c, a)
    scale = length(x) * dist(u, v)
    if not scale or not isfinite(scale):
        return None
    along, across = dot(x, y) / scale, length(cross(x, y)) / scale
    du, dv = v[0] - u[0], v[1] - u[1]
    return u[0] + along * du - across * dv, u[1] + along * dv + across * du


def _walk(source, owners, joints, split):
    """Unroll a single annulus. Prove the patch changes against actual incidence."""
    uses = defaultdict(list)
    for fid, face in source.faces.items():
        if len(face.vertex_ids) != 4 or len(set(face.vertex_ids)) != 4 or len(face.edge_ids) != 4:
            return None
        for i, eid in enumerate(face.edge_ids):
            uses[eid].append((fid, i))
    if len(uses[split]) != 2:
        return None
    start = min(uses[split])
    fid, index = start
    seen, vertices, crossed, chart = set(), set(), set(), {}
    while fid not in seen:
        seen.add(fid)
        face = source.faces[fid]
        a, b, c, d = face.vertex_ids[index:] + face.vertex_ids[:index]
        edge, side, other, rim = face.edge_ids[index:] + face.edge_ids[:index]
        if (a in vertices or b in vertices or len(uses[side]) != 1 or len(uses[rim]) != 1
                or len(uses[other]) != 2):
            return None
        vertices.update((a, b))
        x, y, z, w = (source.vertices[k].position for k in (a, b, c, d))
        if edge == split:
            u, v = (0., 0.), (0., -dist(x, y))
        p = _third(x, y, z, u, v)
        q = _third(x, z, w, u, p) if p is not None else None
        if q is None:
            return None
        patch = owners[fid]
        for vertex, uv in zip((a, b, c, d), (u, v, p, q)):
            if chart.setdefault((patch, vertex), uv) != uv:
                return None
        here = fid, (index + 2) % 4
        left, right = uses[other]
        fid, index = right if left == here else left
        following = source.faces[fid].vertex_ids
        if (following[index], following[(index + 1) % 4]) != (d, c):
            return None
        if patch != owners[fid]:
            if joints.get(other) != {patch, owners[fid]}:
                return None
            crossed.add(other)
        u, v = q, p
    if (fid, index) != start or seen != owners.keys() or crossed != joints.keys():
        return None
    return chart


def _isometric(source, owners, chart):
    triangles = ([], [])
    for fid, face in source.faces.items():
        xyz = tuple(source.vertices[k].position for k in face.vertex_ids)
        uv = tuple(chart[owners[fid], k] for k in face.vertex_ids)
        if not all(isfinite(t) for p in xyz + uv for t in p):
            return False
        lengths = [(dist(xyz[i], xyz[j]), dist(uv[i], uv[j])) for i, j in combinations(range(4), 2)]
        # Compare all four edges and BOTH diagonals in units of the shortest
        # edge. An almost flat, long, thin quad must not hide a twisted end.
        budget = RESIDUAL_TOLERANCE * min(1., min(a for a, _ in lengths))
        if not budget or any(abs(a - b) > budget for a, b in lengths):
            return False
        for i in range(4):
            indices = (i, (i + 1) % 4, (i + 2) % 4)
            triangles[i % 2].append((0, fid, tuple(xyz[j] for j in indices), tuple(uv[j] for j in indices)))
    for rows in triangles:
        quality = measure_uv_quality(rows)[0]
        if not quality.valid or quality.source_degenerate or not quality.stretch_max <= 1 + RESIDUAL_TOLERANCE:
            return False
    return True


def develop_strip(context, assembly, cut):
    topology = context.topology_snapshot
    source = context.source_snapshot
    if (context.feature_snapshot.constraints or len(assembly.decisions) != len(topology.patches)
            or not any(d.reason == STITCH_FRAME_BARRIER for d in assembly.decisions)):
        return None
    joints, split, decisions = {}, None, []
    for d in assembly.decisions:
        edges = topology.chains[d.chain_id].source_edge_ids
        if len(edges) != 1 or edges[0] in joints:
            return None
        joints[edges[0]] = {d.first_patch_id, d.second_patch_id}
        if d.chain_id == cut:
            if d.accepted or not d.reason.startswith(STITCH_SPLIT_BY_FILTER_PREFIX):
                return None
            split = edges[0]
        elif not d.accepted:
            if d.reason != STITCH_FRAME_BARRIER:
                return None
            d = replace(d, accepted=True, reason="isometric unfolding across a quad strip")
        decisions.append(d)
    owners = {fid: pid for pid, patch in topology.patches.items() for fid in patch.source_face_ids}
    if split is None or source.faces.keys() != owners.keys():
        return None
    chart = _walk(source, owners, joints, split)
    if not chart or not _isometric(source, owners, chart):
        return None
    stitched = tuple(sorted(d.chain_id for d in decisions if d.accepted))
    island = Island("island:0", tuple(sorted(topology.patches)), stitched)
    return IslandAssembly((island,), tuple(decisions), {pid: island.id for pid in island.patch_ids}), chart


def certified_pins(context, result, chart, cut):
    if (result.uv_cut_chain_ids != (cut,) or result.axis_parallel_violations or result.seam_length_mismatches
            or result.node_frame_mismatches or result.rail_frame_conflicts or not isfinite(result.residual_max)
            or any(axis.contradiction_by_run for s in result.skeletons for axis in (s.axis_a, s.axis_b))):
        return False
    actual = {(p.patch_id, p.source_vertex_id): p.uv for p in result.vertices if p.pinned}
    if actual.keys() != chart.keys() or len(actual) != len(result.vertices):
        return False
    # The developed frame identifies the same point on every stitched
    # profile and two distinct points at either end of the selected cut.
    sites = defaultdict(set)
    for (_, vertex), uv in actual.items():
        sites[vertex].add(uv)
    split = context.geometry_facts.chain_facts[cut].source_vertex_run
    return (all(len(uv) == (2 if v in split else 1) for v, uv in sites.items())
            and _isometric(context.source_snapshot, result.patch_by_source_face, actual))
