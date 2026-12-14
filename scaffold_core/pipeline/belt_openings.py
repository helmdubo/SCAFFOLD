"""
Layer: pipeline

Rules:
- Observe paired, enclosed contours through existing bevel spans and rails.
- Preserve the actual support, loop and use objects. No join or solve policy.
"""

from collections import Counter
from dataclasses import dataclass

from scaffold_core.layer_1_topology.model import BoundaryLoopKind, Patch, PatchChain
from scaffold_core.layer_2_geometry.measures import cross, dot, subtract
from scaffold_core.pipeline.bevel_belts import (
    BevelBeltPair, _center, _loop_points, _projected_winding, _rail_index,
)
from scaffold_core.pipeline.context import PipelineContext


@dataclass(frozen=True)
class BeltOpening:
    """In support order, each reveal connects the two center uses in belt order."""

    pair: BevelBeltPair
    status: str
    reveals: tuple[Patch, ...] = ()
    sides: tuple[tuple[PatchChain, PatchChain], ...] = ()


def _enclosed(context, inner, outer):
    """Two simple, disjoint loops in the same projection used for winding."""
    normal = context.geometry_facts.patch_facts[inner.patch_id].normal
    rim = _loop_points(context, outer)
    origin = rim[0]
    y = cross(normal, subtract(rim[1], origin))
    x = cross(y, normal)

    def edges(points):
        polygon = [(dot(x, subtract(p, origin)), dot(y, subtract(p, origin))) for p in points]
        return list(zip(polygon, polygon[1:] + polygon[:1]))

    def turn(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    outside, inside = edges(rim), edges(_loop_points(context, inner))
    all_edges = outside + inside
    if len({a for a, b in all_edges}) != len(all_edges):
        return False
    # Sweep along the axis with less overlap. Keep touching boxes: contact
    # between two contours makes the enclosure ambiguous.
    def coverage(i):
        extent = max(a[i] for a, b in all_edges) - min(a[i] for a, b in all_edges)
        return sum(abs(b[i] - a[i]) for a, b in all_edges) / extent if extent else float("inf")

    axis = min((0, 1), key=coverage)
    j = 1 - axis
    ordered = sorted((min(a[axis], b[axis]), max(a[axis], b[axis]), a, b) for a, b in all_edges)
    for i, (_, stop, a, b) in enumerate(ordered):
        low, high = sorted((a[j], b[j]))
        for k in range(i + 1, len(ordered)):
            start, _, c, d = ordered[k]
            if start > stop:
                break
            if b == c or d == a or min(c[j], d[j]) > high or max(c[j], d[j]) < low:
                continue
            if turn(a, b, c) * turn(a, b, d) <= 0 and turn(c, d, a) * turn(c, d, b) <= 0:
                return False
    # Without crossings, one point locates the entire inner boundary.
    p = inside[0][0]
    return sum((a[1] > p[1]) != (b[1] > p[1]) and (turn(a, b, p) > 0) == (b[1] > a[1])
               for a, b in outside) % 2 == 1


def _center_problem(context, belt, across, claims):
    top, loop = context.topology_snapshot, belt.center

    def winding(lid):
        return _projected_winding(context, top.loops[lid])

    if loop is None or top.loops.get(loop.id) is not loop:
        return "CENTER_MISMATCH"
    if claims[loop.id] != 1:
        return "AMBIGUOUS_CENTER"
    if belt.center_winding == "UNRESOLVED" or winding(loop.id) != belt.center_winding:
        return "WINDING_UNRESOLVED"
    if belt.center_winding != "NEGATIVE":
        return "NOT_INNER_CONTOUR"
    patch = top.patches[loop.patch_id]
    others = [top.loops[k] for k in patch.loop_ids if k != loop.id]
    if not others or loop.id not in patch.loop_ids:
        return "NO_ENCLOSING_LOOP"
    outer = [other for other in others if other.kind is not BoundaryLoopKind.DEGRADED
             and winding(other.id) == "POSITIVE"]
    if len(outer) != 1 or not _enclosed(context, loop, outer[0]):
        return "ENCLOSURE_UNRESOLVED"
    # Replay the terminal and junction checks against exactly the supplied
    # profiles. Even a confirmed center cannot stand in for a missing rail.
    checked = _center(top, belt, across, winding)
    if checked.center_status != "CONFIRMED":
        return checked.center_status
    if checked.center is not loop:
        return "CENTER_MISMATCH"
    return None


def _opening(context, pair, across, claims):
    if pair.status != "PAIRED":
        return BeltOpening(pair, pair.status)
    top = context.topology_snapshot
    n = len(pair.supports)
    if len(pair.belts) != 2 or n < 2 or any(len(b.steps) != n for b in pair.belts):
        return BeltOpening(pair, "INCOMPLETE_RING")

    for belt in pair.belts:
        if belt.center_status != "CONFIRMED":
            return BeltOpening(pair, belt.center_status)
    for belt in pair.belts:
        reason = _center_problem(context, belt, across, claims)
        if reason:
            return BeltOpening(pair, reason)

    first, second = pair.belts
    if first.center.patch_id == second.center.patch_id:
        return BeltOpening(pair, "SAME_PATCH")
    reveals, sides = [], []
    back = {s.profile.strip_id: s for s in second.steps}
    used_strips = set(back)
    for i, support in enumerate(pair.supports):
        a, b = support.first, support.second
        if (a.entry is not first.steps[i] or a.exit is not first.steps[(i + 1) % n]
                or b.entry is not back.get(a.exit.profile.strip_id) or b.exit is not back.get(a.entry.profile.strip_id)
                or b.exit is not pair.supports[i - 1].second.entry
                or top.loops.get(support.loop.id) is not support.loop):
            return BeltOpening(pair, "SUPPORT_MISMATCH")
        reveals.append(top.patches[support.loop.patch_id])
        uses = []
        for span in (a, b):
            use = span.entry.outgoing.use
            if (span.exit.incoming.use is not use or use.loop_id != support.loop.id
                    or top.patch_chains.get(use.id) is not use):
                return BeltOpening(pair, "SUPPORT_MISMATCH")
            terminals = across[use.id]
            profile, _, far = terminals[0]
            if profile.strip_id in used_strips:
                return BeltOpening(pair, "REUSED_STRIP")
            used_strips.add(profile.strip_id)
            rail = far.rail
            if top.patch_chains.get(rail.id) is not rail or len(across[rail.id]) != 2:
                return BeltOpening(pair, "AMBIGUOUS_RAIL")
            for _, near, opposite in terminals:
                vertex = rail.start_vertex_id if opposite.endpoint == "END" else rail.end_vertex_id
                if (near.endpoint == opposite.endpoint
                        or opposite.source_vertex_id not in top.vertices[vertex].source_vertex_ids):
                    return BeltOpening(pair, "RAIL_MISMATCH")
            uses.append(rail)
        sides.append(tuple(uses))
    if len({r.id for r in reveals}) != n:
        return BeltOpening(pair, "REUSED_REVEAL")
    return BeltOpening(pair, "THROUGH_OPENING", tuple(reveals), tuple(sides))


def belt_openings(context: PipelineContext, pairs: tuple[BevelBeltPair, ...]) -> tuple[BeltOpening, ...]:
    """Return one observation per inspected pair, retaining rejected paths."""
    pairs = tuple(pairs)
    belts = [b for pair in pairs for b in pair.belts]
    across = _rail_index(s.profile for b in belts for s in b.steps)
    claims = Counter(b.center.id for b in belts if b.center is not None)
    return tuple(_opening(context, p, across, claims) for p in pairs)
