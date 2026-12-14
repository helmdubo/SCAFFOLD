"""
Layer: pipeline

Rules:
- Read whole oriented uses, G2 corner angles and existing G3 crossings.
- A crossing from a family is necessary but cannot overrule an actual bend.
- A perpendicular side can be a rib of another path and have its own path.
- Keep cycles and surface lines without a common plane. Choose no cut or UV axis.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import pi

from scaffold_core.constants import DEFAULT_FLOAT_EPSILON
from scaffold_core.ids import ChainId
from scaffold_core.layer_1_topology.model import PatchChain
from scaffold_core.layer_3_relations.model import CrossingRecord
from scaffold_core.layer_3_relations.run_corners import RIGHT_CORNER_ANGLES
from scaffold_core.pipeline.chain_plane import ChainPlane, measure_chain_plane
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.loop_sides import LoopSides


@dataclass(frozen=True)
class SurfaceLink:
    before: PatchChain
    after: PatchChain
    hinge: ChainId | None
    angle: float | None
    crossing: CrossingRecord | None
    plane: ChainPlane
    status: str


@dataclass(frozen=True)
class SurfaceSpine:
    uses: tuple[PatchChain, ...]
    ribs: tuple[PatchChain, ...]
    plane: ChainPlane
    status: str
    deviations: tuple[PatchChain, ...] = ()

    @property
    def straighten_candidate(self) -> bool:
        """An open common-plane path. A cut or a solver constraint is a later decision."""
        return self.status in ("SINGLE", "OPEN") and self.plane.status in ("PLANAR", "COLLINEAR")


def _crossings(relations):
    # Require the endpoints of these runs. The same patches can meet at
    # several nodes, and a shared-chain station is never a successive step.
    runs = {e.id: e for e in relations.patch_chain_directional_evidence}
    nodes = {n.id: n for n in relations.scaffold_nodes}
    junctions = {j.id: j for j in relations.run_endpoint_junctions}
    by_key = defaultdict(list)
    for family in relations.connected_direction_families:
        for c in family.crossing_records:
            if c.kind not in ("SCAFFOLD_NODE", "IN_PATCH_GEODESIC"):
                continue
            a, b = runs.get(c.first_directional_evidence_id), runs.get(c.second_directional_evidence_id)
            if (not a or not b or a.parent_chain_id == b.parent_chain_id
                    or (a.patch_chain_id, b.patch_chain_id) != (c.first_patch_chain_id, c.second_patch_chain_id)
                    or (a.patch_id, b.patch_id) != (c.first_patch_id, c.second_patch_id)):
                continue
            if c.kind == "SCAFFOLD_NODE":
                node = nodes.get(c.scaffold_node_id)
                adj = relations.patch_adjacencies.get(c.patch_adjacency_id)
                if (not node or not adj or adj.chain_id != c.shared_chain_id
                        or {a.patch_id, b.patch_id} != {adj.first_patch_id, adj.second_patch_id}):
                    continue
                sources = node.source_vertex_ids
            else:
                junction = junctions.get(c.run_endpoint_junction_id)
                if not junction or c.shared_chain_id is not None or a.loop_id != b.loop_id:
                    continue
                sources = (junction.source_vertex_id,)
            for left, right in ((a, b), (b, a)):
                if left.end_source_vertex_id == right.start_source_vertex_id in sources:
                    key = left.patch_chain_id, right.patch_chain_id, left.end_source_vertex_id, c.shared_chain_id
                    by_key[key].append(c)
    return by_key


def _links(context, loops, linear):
    top = context.topology_snapshot
    crossings = _crossings(context.relation_snapshot)
    following, angles, twins = {}, {}, {}
    for loop in loops:
        if loop.status == "UNRESOLVED":
            continue
        for i, use in enumerate(loop.uses):
            following[loop.uses[i - 1].id] = use
            angles[use.id] = loop.angles[i]
    for adj in context.relation_snapshot.patch_adjacencies.values():
        a, b = top.patch_chains[adj.first_patch_chain_id], top.patch_chains[adj.second_patch_chain_id]
        if a.orientation_sign != b.orientation_sign and a.id in following and b.id in following:
            twins[a.id], twins[b.id] = b, a

    def measure(a, b, angle, hinge=None):
        plane = measure_chain_plane(context, (a, b))
        vertex = top.vertices[a.end_vertex_id]
        evidence = [record for v in vertex.source_vertex_ids for record in crossings.get((a.id, b.id, v, hinge), ())]
        crossing = evidence[0] if len(evidence) == 1 else None
        if angle is None or plane.status == "UNRESOLVED":
            status = "UNRESOLVED"
        elif a.id not in linear or b.id not in linear:
            status = "NOT_TWO_LINES"
        elif a.chain_id == b.chain_id:
            status = "SAME_CHAIN"
        elif abs(angle - pi) <= DEFAULT_FLOAT_EPSILON:
            status = "CONTINUES" if crossing else ("AMBIGUOUS" if evidence else "NO_CROSSING")
        elif any(abs(angle - right) <= DEFAULT_FLOAT_EPSILON for right in RIGHT_CORNER_ANGLES):
            status = "ORTHOGONAL"
        else:
            status = "TURN"
        return SurfaceLink(a, b, hinge, angle, crossing, plane, status)

    for uid, side in following.items():
        incoming = top.patch_chains[uid]
        yield measure(incoming, side, angles[side.id])
        # At the same end of the hinge, arrive on the first patch and leave
        # on the second. Only the two incident sectors enter the angle.
        twin = twins.get(side.id)
        if twin is not None:
            leaving = following[twin.id]
            first, second = angles[side.id], angles[leaving.id]
            combined = None if first is None or second is None else first + second
            yield measure(incoming, leaving, combined, side.chain_id)


def _unambiguous(links):
    candidates = [link for link in links if link.status == "CONTINUES"]
    outgoing = Counter(link.before.id for link in candidates)
    incoming = Counter(link.after.id for link in candidates)
    return tuple(replace(link, status="AMBIGUOUS")
                 if link.status == "CONTINUES" and (outgoing[link.before.id] > 1 or incoming[link.after.id] > 1)
                 else link for link in links)


def surface_paths(context: PipelineContext, loops: tuple[LoopSides, ...]):
    """Maximal one-to-one walks within the measured directional families."""
    linear = {u.id: u for loop in loops if loop.status != "UNRESOLVED"
              for u, status in zip(loop.uses, loop.side_status) if status == "LINE"}
    links = _unambiguous(tuple(_links(context, loops, linear)))
    following, ribs = {}, defaultdict(list)
    for link in links:
        if link.status == "CONTINUES":
            following[link.before.id] = link.after.id
        elif link.status == "ORTHOGONAL" and link.hinge is None:
            ribs[link.before.id].append(link.after)
            ribs[link.after.id].append(link.before)

    spines, seen = [], set()
    heads = linear.keys() - set(following.values())
    # An ID only rotates the presentation of a closed path. It cannot open it.
    for start in (*sorted(heads), *sorted(linear)):
        if start in seen:
            continue
        ids = []
        cursor = start
        while cursor not in seen:
            seen.add(cursor)
            ids.append(cursor)
            cursor = following.get(cursor)
            if cursor is None:
                break
        path = tuple(linear[uid] for uid in ids)
        members = set(ids)
        sides = {u.id: u for uid in ids for u in ribs[uid] if u.id not in members}
        closed = cursor == start or path[0].start_vertex_id == path[-1].end_vertex_id
        status = "CLOSED" if closed else "SINGLE" if len(ids) == 1 else "OPEN"
        spines.append(SurfaceSpine(path, tuple(sides.values()), measure_chain_plane(context, path), status))
    return links, tuple(spines)


def opposite_spines(spines, loops):
    """Pair complete paths through opposite sides in every traversed loop.

    Both sides keep their own metric lengths. Closed walks can start at
    different corners, but must agree on every step after rotation.
    """
    opposite = {a.id: b.id for loop in loops for x, y in loop.opposites for a, b in ((x, y), (y, x))}
    stations = {u.id: (i, j) for i, spine in enumerate(spines) for j, u in enumerate(spine.uses)}
    pairs = []
    for i, path in enumerate(spines):
        n = len(path.uses)
        j, start = stations.get(opposite.get(path.uses[0].id), (-1, -1))
        if j <= i or path.status != spines[j].status or len(spines[j].uses) != n:
            continue
        if path.status != "CLOSED" and start != n - 1:
            continue
        if all(opposite.get(u.id) == spines[j].uses[(start-k) % n].id for k, u in enumerate(path.uses)):
            pairs.append((path, spines[j]))
    return tuple(pairs)


@dataclass(frozen=True)
class SpineSection:
    first: PatchChain
    second: PatchChain
    start: PatchChain
    end: PatchChain


def spine_sections(pairs, loops):
    """Read complete opposite_spines in first-path order, independently of corner angles."""
    sides = defaultdict(list)
    for loop in loops:
        for x, y in loop.opposites:
            for a, b in ((x, y), (y, x)):
                sides[a.id].append((b, loop.uses))
    pairs = tuple(pairs)
    claims = Counter(u.id for pair in pairs for s in pair for u in s.uses)
    sections = []
    for first, second in pairs:
        if len(first.uses) <= 1 or len(first.uses) != len(second.uses):
            continue
        peers = {u.id for u in second.uses}
        rows = []
        for a in first.uses:
            if len(sides[a.id]) != 1:
                break
            (b, uses), = sides[a.id]
            if b.id not in peers or len(sides[b.id]) != 1 or claims[a.id] != 1 or claims[b.id] != 1:
                break
            i = a.position_in_loop
            rows.append(SpineSection(a, b, uses[i - 1], uses[(i + 1) % 4]))
        else:
            sections.extend(rows)
    return tuple(sections)


def paired_sections(graph):
    """Walk a complete row of distinct panels between two reciprocal spines."""
    sections = {s.first.id: s for s in graph.spine_sections}
    for first, second in graph.opposite_spines:
        if first.status not in ("OPEN", "CLOSED") or second.status != first.status:
            continue
        if not all(u.id in sections for u in first.uses):
            continue
        rows = tuple(sections[u.id] for u in first.uses)
        if len({r.first.patch_id for r in rows}) != len(rows):
            continue
        closed = first.status == "CLOSED"
        rails = [r.start.chain_id for r in rows]
        if not closed:
            rails.append(rows[-1].end.chain_id)
        if len(set(rails)) != len(rails):
            continue
        if all(a.end.chain_id == b.start.chain_id and a.end.orientation_sign == -b.start.orientation_sign
               for a, b in zip(rows, rows[1:] + (rows[:1] if closed else ()))):
            yield first, second, rows


def complete_belt_spines(context, loops, links, spines, pairs):
    """Extend a unique pair of strict runs around reciprocal exterior belts.

    A measured turn stays a turn. Only the scope of the two paths changes.
    """
    if not pairs:
        return spines
    peers = {a.uses[0].id: b for pair in opposite_spines(spines, loops) for a, b in (pair, pair[::-1])
             if a.status == "OPEN" and len(a.uses) > 1}
    if not peers:
        return spines
    owners = {u.id: s for s in spines for u in s.uses}
    sides = {loop.loop.id: loop for loop in loops}
    measured = {u.id for loop in loops for u, status in zip(loop.uses, loop.side_status)
                if status in ("LINE", "SIDE_TURNS")}
    crossings = defaultdict(list)
    for link in links:
        if (link.before.id in measured and link.after.id in measured
                and link.status in ("CONTINUES", "TURN", "NOT_TWO_LINES")
                and link.crossing and link.crossing.kind == "SCAFFOLD_NODE"):
            crossings[link.before.id, link.hinge].append(link.after.id)

    def extend(belt):
        path = []
        for i, step in enumerate(belt.steps):
            a, end, b = step.incoming, step.profile.end_use, step.outgoing
            if (end is None or crossings[a.use.id, a.rail.chain_id] != [end.id]
                    or crossings[end.id, b.rail.chain_id] != [b.use.id]
                    or b.use is not belt.steps[(i + 1) % len(belt.steps)].incoming.use):
                return None
            path.extend((a.use, end))

        members = {u.id for u in path}
        parts = {s.uses[0].id: s for u in path if (s := owners.get(u.id)) is not None}
        runs = [s for s in parts.values() if s.status != "SINGLE"]
        if len(members) != len(path) or len(runs) != 1:
            return None
        run, = runs
        head = run.uses[0]
        if head.id not in peers or head.id not in members:
            return None
        start = path.index(head)
        cycle = tuple(path[start:] + path[:start])
        n = len(run.uses)
        if cycle[:n] != run.uses:
            return None
        plane = measure_chain_plane(context, cycle)
        if plane.status == "UNRESOLVED":
            return None
        ribs = {r.id: r for s in parts.values() for r in s.ribs if r.id not in members}
        return SurfaceSpine(cycle, tuple(ribs.values()), plane, "CLOSED", cycle[n:])

    candidates = []
    for pair in pairs:
        if (pair.status != "PAIRED" or len(pair.belts) != 2
                or any(s.winding != "POSITIVE" for s in pair.supports)
                or any(b.status != "CLOSED" or b.center is None or b.center_status != "CONFIRMED"
                       or b.center_winding != "POSITIVE" or len(b.steps) != len(pair.supports)
                       for b in pair.belts)):
            continue
        a, b = map(extend, pair.belts)
        if (a and b and peers[a.uses[0].id] is owners[b.uses[0].id]
                and opposite_spines((a, b), (sides[u.loop_id] for u in a.uses))):
            candidates.append((a, b))

    # Competing claims invalidate both pairs, independent of discovery order.
    claims = Counter(u.id for pair in candidates for s in pair for u in s.uses)
    accepted = [s for pair in candidates if all(claims[u.id] == 1 for p in pair for u in p.uses) for s in pair]
    absorbed = {u.id for s in accepted for u in s.deviations}
    replacements = {s.uses[0].id: s for s in accepted}
    return tuple(replacements.get(s.uses[0].id, s) for s in spines if s.uses[0].id not in absorbed)
