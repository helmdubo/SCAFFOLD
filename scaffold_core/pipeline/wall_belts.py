"""
Layer: pipeline

Rules:
- Trace reciprocal G3 crossings on both ends of each exterior wall contact.
- Measure interior stations of paired wall cycles before constructing any quilt.
- Verify the chosen opening and both wall paths on the assembled tree.
"""

from collections import defaultdict
from dataclasses import dataclass, replace
from math import isclose, isfinite

from scaffold_core.constants import DEFAULT_FLOAT_EPSILON
from scaffold_core.layer_2_geometry.measures import dot
from scaffold_core.layer_3_relations.model import DihedralKind, PatchChainShapeKind
from scaffold_core.layer_5_runtime.islands import STITCH_DEFECT_TOLERANCE
from scaffold_core.pipeline.bevel_belts import _projected_winding
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.inspection import inspect_chain_structure
from scaffold_core.user_filters.model import PatchClass, SeamDirective, SeamDirectiveKind


@dataclass(frozen=True)
class WallBelt:
    members: frozenset[str]
    rails: frozenset[str]
    cut: str
    contacts: frozenset[str]
    inner_members: frozenset[str]
    inner_rails: frozenset[str]


def _cycles(context, vertical, winding, seams):
    top = context.topology_snapshot
    up = context.filter_snapshot.options.world_up
    links = defaultdict(list)
    for link in inspect_chain_structure(context).links:
        if link.hinge and link.crossing and link.crossing.kind == "SCAFFOLD_NODE":
            links[link.hinge].append(link)
    # Only a single, complete surface line on *both* occurrences can
    # bridge a local angular defect. Chord straightness alone is insufficient.
    lines = {s.patch_chain_id for s in context.relation_snapshot.patch_chain_shape_relations
             if s.kind is PatchChainShapeKind.SURFACE_LINE
             and len(s.segment_indices) == len(top.chains[s.chain_id].source_edge_ids)}
    edges = defaultdict(dict)
    for k, pair in links.items():
        if len(pair) != 2 or k not in seams:
            continue
        a = seams[k]
        u, v = top.patch_chains[a.first_patch_chain_id], top.patch_chains[a.second_patch_chain_id]
        if (u.id not in lines or v.id not in lines or u.start_vertex_id == u.end_vertex_id
                or not {u.patch_id, v.patch_id} <= vertical or u.orientation_sign == v.orientation_sign
                or winding[u.loop_id] != "POSITIVE" or winding[v.loop_id] != "POSITIVE"
                or {(x.before.loop_id, x.after.loop_id) for x in pair} != {(u.loop_id, v.loop_id), (v.loop_id, u.loop_id)}
                or {x.before.end_vertex_id for x in pair} != {u.start_vertex_id, u.end_vertex_id}):
            continue
        segments = context.geometry_facts.chain_facts[k].segments
        if not any(all(sign * dot(up, s.direction) > 0 for s in segments) for sign in (1, -1)):
            continue
        edges[u.patch_id][k] = v.patch_id
        edges[v.patch_id][k] = u.patch_id

    seen = set()
    for start in edges:
        if start in seen:
            continue
        members, stack = set(), [start]
        while stack:
            p = stack.pop()
            if p not in members:
                members.add(p)
                stack.extend(edges[p].values())
        seen.update(members)
        if len(members) >= 3 and all(len(edges[p]) == 2 for p in members):
            yield frozenset(members), frozenset(k for p in members for k in edges[p])


def _defects(context, seams):
    """G2 angle defects at internal stations only. Never infer one from an end corner."""
    samples = {}
    for vid, facts in context.geometry_facts.vertex_facts.items():
        for source in context.topology_snapshot.vertices[vid].source_vertex_ids:
            if facts.is_boundary or source in samples or not isfinite(facts.angle_defect):
                samples[source] = None
            else:
                samples[source] = abs(facts.angle_defect)
    defects = {}
    for k in seams:
        run = context.geometry_facts.chain_facts[k].source_vertex_run
        values = [samples.get(v) for v in run[1:-1]]
        if None not in values:
            defects[k] = max(values, default=0.)
    return defects


def _reveals(top, seams, winding, members, inner):
    """A reveal on two opposing window contours must not bridge their rings."""
    edges = defaultdict(lambda: defaultdict(set))
    walls = members | inner
    for k, a in seams.items():
        u, v = top.patch_chains[a.first_patch_chain_id], top.patch_chains[a.second_patch_chain_id]
        for wall, peer in ((u, v), (v, u)):
            if (peer.patch_id not in walls and winding.get(wall.loop_id) == "NEGATIVE"
                    and winding.get(peer.loop_id) == "POSITIVE"):
                edges[peer.loop_id][wall.patch_id].add(k)
    return {k for neighbours in edges.values() if members.intersection(neighbours)
            for p in inner.intersection(neighbours) for k in neighbours[p]}


def plan_wall_belts(context: PipelineContext) -> tuple[PipelineContext, tuple[WallBelt, ...]]:
    """Separate one convex belt from its concave partner at their opening contacts."""
    fs, top = context.filter_snapshot, context.topology_snapshot
    if not fs or not fs.options.world_up:
        return context, ()
    vertical = {p.patch_id for p in fs.patch_classes if p.patch_class is PatchClass.VERTICAL and not p.is_bevel}
    seams = {a.chain_id: a for a in context.relation_snapshot.patch_adjacencies.values()}
    existing = {d.chain_id for d in fs.directives}
    bridges = [a for k, a in seams.items() if k not in existing and {a.first_patch_id, a.second_patch_id} <= vertical
               and all(len(top.patches[p].loop_ids) > 1 for p in (a.first_patch_id, a.second_patch_id))]
    if not bridges:
        return context, ()
    defects = _defects(context, seams)
    noisy = {k for k, value in defects.items() if value > STITCH_DEFECT_TOLERANCE}
    if len(noisy) < 2:
        return context, ()
    winding = {l.id: _projected_winding(context, l) for l in top.loops.values() if l.patch_id in vertical}
    contacts = [(a.first_patch_id, a.second_patch_id) for a in bridges if a.chain_id in defects and a.chain_id not in noisy
                if all(winding[top.patch_chains[u].loop_id] == "NEGATIVE"
                       for u in (a.first_patch_chain_id, a.second_patch_chain_id))]
    if not contacts:
        return context, ()
    unique = {p for p in vertical if sum(winding[k] == "POSITIVE" for k in top.patches[p].loop_ids) == 1}
    outer, inner = [], []
    for ps, ks in _cycles(context, unique, winding, seams):
        if not ks <= defects.keys() or ks & existing:
            continue
        kinds = {seams[k].dihedral_kind for k in ks}
        if kinds == {DihedralKind.CONVEX} and len(ks & noisy) >= 2:
            outer.append((ps, ks))
        if kinds == {DihedralKind.CONCAVE} and not ks & noisy:
            inner.append((ps, ks))
    candidates = [(ps, ks, target, other) for ps, ks in outer for target, other in inner
                  if any((a in ps and b in target) or (b in ps and a in target) for a, b in contacts)]
    if len(candidates) != 1:
        return context, ()
    members, rails, target, other = candidates[0]
    peak = max(defects[k] for k in rails)
    openings = [k for k in rails if isclose(defects[k], peak, rel_tol=DEFAULT_FLOAT_EPSILON)]
    if len(openings) != 1:
        return context, ()
    cut, = openings
    incident = {k for k, a in seams.items() if members.intersection((a.first_patch_id, a.second_patch_id))}
    # A reveal already blocked by interior curvature has no alternative
    # attachment. Leave its decision and diagnostics with the ordinary G5 gate.
    incident.update(k for k in _reveals(top, seams, winding, members, target)
                    if k in defects and k not in noisy)
    if any(d.kind is SeamDirectiveKind.JOIN and d.chain_id in incident for d in fs.directives):
        return context, ()
    joins = rails - {cut}
    added = tuple(SeamDirective(k, a.first_patch_id, a.second_patch_id,
                                SeamDirectiveKind.JOIN if k in joins else SeamDirectiveKind.SPLIT,
                                "Paired wall belt")
                  for k, a in seams.items() if k in incident and k not in existing)
    trial = replace(context, filter_snapshot=replace(fs, directives=fs.directives + added))
    return trial, (WallBelt(members, rails, cut, frozenset(incident - rails), target, other),)


def wall_belt_islands(belts, assembly) -> frozenset[str]:
    if not belts:
        return frozenset()
    accepted = {d.chain_id for d in assembly.decisions if d.accepted}
    refused = {d.chain_id for d in assembly.decisions if not d.accepted}
    ids = set()
    for belt in belts:
        matches = [q for q in assembly.islands if set(q.patch_ids) == belt.members]
        joins = belt.rails - {belt.cut}
        if (len(matches) != 1 or set(matches[0].stitched_chain_ids) != joins
                or any(assembly.island_by_patch_id.get(p) != matches[0].id for p in belt.members)):
            raise ValueError("WALL_BELT_MEMBERSHIP")
        if (accepted & belt.rails != joins or accepted & belt.contacts
                or not belt.contacts <= refused or belt.cut not in refused):
            raise ValueError("WALL_BELT_STITCH_DELTA")
        partners = [q for q in assembly.islands if belt.inner_members <= set(q.patch_ids)]
        sewn = accepted & belt.inner_rails
        if (len(partners) != 1 or len(belt.inner_rails - sewn) != 1
                or set(partners[0].stitched_chain_ids) & belt.inner_rails != sewn
                or any(assembly.island_by_patch_id.get(p) != partners[0].id for p in belt.inner_members)):
            raise ValueError("WALL_BELT_PARTNER")
        ids.add(matches[0].id)
    return frozenset(ids)
