"""
Layer: pipeline

Rules:
- Trace measured profiles along oriented support occurrences, never physical
  edges, patch identity, contact identity or angle similarity.
- A branch or inconsistent orientation invalidates the connected walk.
  Preserve every input profile, including failures. No joins or UV edits.
- Pair two boundaries only by reciprocal strip rails in opposite order.
  Report local turns in radians, including the supporting use between profiles.
"""

from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cache
from math import fsum, isfinite
from typing import Iterable

from scaffold_core.layer_1_topology.model import BoundaryLoop, BoundaryLoopKind
from scaffold_core.layer_2_geometry.measures import EPSILON, dot, length, polyline_chord_area_vector
from scaffold_core.pipeline.bevel_binding import BevelBinding
from scaffold_core.pipeline.bevel_profiles import BevelPort, BevelProfile, bevel_profiles
from scaffold_core.pipeline.chain_plane import chain_geometry_problem, start_offset
from scaffold_core.pipeline.context import PipelineContext


@dataclass(frozen=True)
class BevelBeltStep:
    profile: BevelProfile
    reverse: bool

    @property
    def incoming(self) -> BevelPort:
        return self.profile.ports[1 if self.reverse else 0]

    @property
    def outgoing(self) -> BevelPort:
        return self.profile.ports[0 if self.reverse else 1]

    @property
    def turns(self) -> tuple[float, ...]:
        # DD-51: the patch winding fixes the interior angle. The binding
        # can exchange A/B, changing the order but not the measured signs.
        return self.profile.turns[::-1] if self.reverse else self.profile.turns


@dataclass(frozen=True)
class BevelBelt:
    steps: tuple[BevelBeltStep, ...]
    status: str
    center: BoundaryLoop | None = None
    center_status: str = "NOT_INSPECTED"
    center_winding: str = "UNRESOLVED"

    @property
    def turns(self) -> tuple[float, ...] | None:
        """One pass over the measured path. Open tips stop at the end profiles."""
        if self.status not in ("OPEN", "CLOSED"):
            return None
        values = []
        for i, step in enumerate(self.steps):
            values.extend(step.turns)
            if i + 1 < len(self.steps) or self.status == "CLOSED":
                following = self.steps[(i + 1) % len(self.steps)]
                inner = step.outgoing.inner_turns
                if inner is None or inner != following.incoming.inner_turns:
                    return None
                values.extend(inner)
        return tuple(values)


def _support_error(claims):
    use = claims[0][1].use
    if any(port.use is not use or port.rail.id == use.id or port.rail.loop_id != use.loop_id
           or port.rail.patch_id != use.patch_id for _, port in claims):
        return "AMBIGUOUS_SUPPORT"
    if len(claims) > 2 or len({p.endpoint for _, p in claims}) != len(claims):
        return "AMBIGUOUS_PORT"
    vertices = {port.source_vertex_id for _, port in claims}
    if (None in (use.start_vertex_id, use.end_vertex_id) or use.start_vertex_id == use.end_vertex_id
            or None in vertices or len(vertices) != len(claims)):
        return "AMBIGUOUS_ENDPOINT"
    return None


def _order(step):
    # Presentation only, after connectivity and direction have been fixed.
    p = step.profile
    return (p.strip_id, p.slot, p.status, p.edge_ids, p.turns, p.junction_id or "",
            tuple((port.use.id, port.endpoint, port.source_vertex_id, port.rail.id) for port in p.ports))


def trace_bevel_belts(profiles: Iterable[BevelProfile]) -> tuple[BevelBelt, ...]:
    """Follow each support from START to END, so its next profile enters at END.

    An absent peer leaves a path open. No path is reported through an
    ambiguous component, even if one of its possible pairings closes a cycle.
    Such steps are returned individually with the cause of the ambiguity.
    """
    steps, issues, neighbours = [], [], []
    slots, claims = defaultdict(list), defaultdict(list)
    for i, profile in enumerate(profiles):
        measured = profile.status == "MEASURED"
        ends = tuple(p.endpoint for p in profile.ports)
        steps.append(BevelBeltStep(profile, ends == ("START", "END")))
        issues.append(set())
        neighbours.append(set())
        slots[profile.strip_id, profile.slot].append(i)
        if not measured:
            continue
        if ends not in (("START", "END"), ("END", "START")):
            issues[i].add("AMBIGUOUS_DIRECTION")
        for port in profile.ports:
            claims[port.use.id].append((i, port))

    for owners in slots.values():
        if len(owners) > 1:
            for i in owners:
                issues[i].add("AMBIGUOUS_PROFILE")

    following, previous = {}, {}
    for ports in claims.values():
        error = _support_error(ports)
        if error:
            for i, _ in ports:
                issues[i].add(error)
        elif len(ports) == 2:
            (a, first), (b, _) = ports
            if first.endpoint == "END":
                a, b = b, a
            # This undirected incidence is only for propagating errors.
            # The directed continuation exists solely for a valid profile.
            neighbours[a].add(b)
            neighbours[b].add(a)
            if not issues[a] and not issues[b]:
                following[a], previous[b] = b, a

    belts = []
    remaining = set(range(len(steps)))
    while remaining:
        seed = remaining.pop()
        component, pending = {seed}, [seed]
        while pending:
            for other in neighbours[pending.pop()]:
                if other in remaining:
                    remaining.remove(other)
                    component.add(other)
                    pending.append(other)
        errors = set().union(*(issues[i] for i in component))
        if errors or steps[seed].profile.status != "MEASURED":
            for i in component:
                step = steps[i]
                reason = step.profile.status if step.profile.status != "MEASURED" else min(errors)
                belts.append(BevelBelt((step,), reason))
            continue
        heads = [i for i in component if i not in previous]
        # The unique open head is topological. A cycle has no preferred
        # first step, so only its rotation uses the presentation order.
        head = heads[0] if heads else min(component, key=lambda i: _order(steps[i]))
        path = [steps[head]]
        cursor = following.get(head)
        while cursor is not None and cursor != head:
            path.append(steps[cursor])
            cursor = following.get(cursor)
        belts.append(BevelBelt(tuple(path), "OPEN" if heads else "CLOSED"))
    return tuple(sorted(belts, key=lambda belt: _order(belt.steps[0])))


@dataclass(frozen=True)
class BevelSpan:
    """A support use between two complete profiles, in boundary order."""

    entry: BevelBeltStep
    exit: BevelBeltStep

    @property
    def turns(self) -> tuple[float, ...]:
        return self.entry.turns + self.entry.outgoing.inner_turns + self.exit.turns

    @property
    def net_turn(self) -> float:
        return fsum(self.turns)

    @property
    def total_bend(self) -> float:
        return fsum(map(abs, self.turns))


@dataclass(frozen=True)
class BevelSupport:
    """Opposite spans on one patch loop. Adjacent spans share one profile."""

    first: BevelSpan
    second: BevelSpan
    loop: BoundaryLoop
    winding: str


@dataclass(frozen=True)
class BevelBeltPair:
    belts: tuple[BevelBelt, ...]
    status: str
    supports: tuple[BevelSupport, ...] = ()


def _loop_points(context, loop):
    """Walk every edge in the loop, including the interiors of curved uses."""
    facts, top = context.geometry_facts, context.topology_snapshot
    points = []
    last = None
    for i, uid in enumerate(loop.patch_chain_ids):
        use = top.patch_chains.get(uid)
        if (not use or use.loop_id != loop.id or use.patch_id != loop.patch_id
                or use.position_in_loop != i or use.orientation_sign not in (-1, 1)):
            return ()
        chain = facts.chain_facts.get(use.chain_id)
        if chain_geometry_problem(top.chains.get(use.chain_id), chain, use):
            return ()
        start = len(points)
        if use.orientation_sign == 1:
            points.extend(s.start_position for s in chain.segments)
            end = chain.segments[-1].end_position
        else:
            points.extend(s.end_position for s in reversed(chain.segments))
            end = chain.segments[0].start_position
        if len(loop.patch_chain_ids) == 1:
            offset = start_offset(top, use, chain.source_vertex_run[::use.orientation_sign], len(points))
            if offset and points[0] == end:
                return tuple(points[offset:] + points[:offset])
        if last is not None and points[start] != last:
            return ()
        last = end
    return tuple(points) if points and points[0] == last else ()


def _projected_winding(context, loop):
    """G1's kind may depend on IDs. The projected sign alone cannot prove a hole."""
    patch = context.geometry_facts.patch_facts.get(loop.patch_id)
    if patch is None:
        return "UNRESOLVED"
    area = polyline_chord_area_vector(_loop_points(context, loop))
    if area is None:
        return "UNRESOLVED"
    signed = dot(area, patch.normal)
    if not isfinite(signed) or abs(signed) <= EPSILON * length(area):
        return "UNRESOLVED"
    return "POSITIVE" if signed > 0 else "NEGATIVE"


def _pair(topology, belts, winding):
    a, b = belts
    front, back = a.steps, b.steps[::-1]
    if a.status != b.status:
        return BevelBeltPair(belts, "PATH_KIND_MISMATCH")
    if a.status == "CLOSED":
        # Each strip occurs once, so only one rotation can be reciprocal.
        k = next(i for i, s in enumerate(back) if s.profile.strip_id == front[0].profile.strip_id)
        back = back[k:] + back[:k]
    for x, y in zip(front, back):
        if (x.profile.strip_id != y.profile.strip_id or x.profile.slot == y.profile.slot
                or x.outgoing.rail is not y.incoming.rail or x.incoming.rail is not y.outgoing.rail
                or x.outgoing.use is y.incoming.use or x.incoming.use is y.outgoing.use):
            return BevelBeltPair(belts, "NON_RECIPROCAL_RAILS")

    supports = []
    for i in range(len(front) if a.status == "CLOSED" else len(front) - 1):
        j = (i + 1) % len(front)
        first, second = BevelSpan(front[i], front[j]), BevelSpan(back[j], back[i])
        loop = topology.loops[first.entry.outgoing.use.loop_id]
        if loop.kind is BoundaryLoopKind.DEGRADED:
            return BevelBeltPair(belts, "DEGRADED_LOOP")
        for span in (first, second):
            start, end = span.entry.outgoing, span.exit.incoming
            if (start.use is not end.use or start.use.loop_id != loop.id
                    or start.use.patch_id != loop.patch_id):
                return BevelBeltPair(belts, "SUPPORT_MISMATCH")
            if start.inner_turns is None or start.inner_turns != end.inner_turns:
                return BevelBeltPair(belts, "SUPPORT_TURN_UNRESOLVED")
        supports.append(BevelSupport(first, second, loop, winding(loop.id)))
    return BevelBeltPair(belts, "PAIRED" if a.status == "CLOSED" else "OPEN_PAIR", tuple(supports))


def _center(topology, belt, across, winding):
    """Follow the other rail of each longitudinal strip to a single, complete boundary."""
    if belt.status != "CLOSED":
        return replace(belt, center_status="NOT_CLOSED")
    rails = []
    for i, step in enumerate(belt.steps):
        other = belt.steps[(i + 1) % len(belt.steps)]
        use = step.outgoing.use
        # A profile entering the longitudinal rail meets the START of
        # the support use. Its other end must reach the next junction.
        ends = across.get(use.id, ())
        if len(ends) != 2:
            return replace(belt, center_status="MISSING_RAIL" if len(ends) < 2 else "AMBIGUOUS_RAIL")
        (p, near, far), (q, end, opposite) = sorted(ends, key=lambda row: row[1].endpoint)
        if (near.rail is not use or end.rail is not use or far.rail is not opposite.rail
                or p.strip_id != q.strip_id or p.slot == q.slot
                or (near.endpoint, end.endpoint) != ("END", "START")
                or near.source_vertex_id != step.outgoing.source_vertex_id
                or end.source_vertex_id != other.incoming.source_vertex_id):
            return replace(belt, center_status="RAIL_MISMATCH")
        if (p.junction_id is None or q.junction_id is None
                or p.junction_id != step.profile.junction_id or q.junction_id != other.profile.junction_id):
            return replace(belt, center_status="JUNCTION_MISMATCH")
        rails.append(far.rail)
    loop = topology.loops[rails[0].loop_id]
    if (loop.kind is BoundaryLoopKind.DEGRADED or len(loop.patch_chain_ids) != len(rails)
            or any(s.outgoing.use.patch_id == loop.patch_id for s in belt.steps)):
        return replace(belt, center_status="INCOMPLETE_LOOP")
    # The facing loop winds in reverse. Set equality would also admit a
    # permutation that crosses to a different corner of the same patch.
    start = rails[0].position_in_loop
    if any(r.loop_id != loop.id or r.id != loop.patch_chain_ids[(start - i) % len(rails)]
           for i, r in enumerate(rails)):
        return replace(belt, center_status="LOOP_ORDER_MISMATCH")
    return replace(belt, center=loop, center_status="CONFIRMED", center_winding=winding(loop.id))


def _rail_index(profiles):
    across = defaultdict(list)
    for profile in profiles:
        if profile.status == "MEASURED":
            a, b = profile.ports
            across[a.rail.id].append((profile, a, b))
            across[b.rail.id].append((profile, b, a))
    return across


def inspect_bevel_belts(context: PipelineContext, binding: BevelBinding) -> tuple[BevelBeltPair, ...]:
    """Read both paths before quilt planning, retaining every unpaired occurrence."""
    topology = context.topology_snapshot

    @cache
    def winding(loop_id):
        return _projected_winding(context, topology.loops[loop_id])

    candidates = defaultdict(list)
    result = []
    profiles = bevel_profiles(context, binding)
    across = _rail_index(profiles)
    for trace in trace_bevel_belts(profiles):
        belt = _center(topology, trace, across, winding)
        if belt.status not in ("OPEN", "CLOSED"):
            result.append(BevelBeltPair((belt,), belt.status))
            continue
        strips = frozenset(step.profile.strip_id for step in belt.steps)
        if belt.status == "CLOSED" and len(belt.steps) == 1:
            # A local span needs two distinct terminal profiles.
            result.append(BevelBeltPair((belt,), "SINGLE_STRIP_LOOP"))
        elif len(strips) != len(belt.steps):
            result.append(BevelBeltPair((belt,), "RETURNS_TO_STRIP"))
        else:
            candidates[strips].append(belt)
    for group in candidates.values():
        if len(group) == 2:
            result.append(_pair(topology, tuple(group), winding))
        else:
            result.extend(BevelBeltPair((belt,), "UNPAIRED") for belt in group)
    return tuple(result)
