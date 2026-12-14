"""
Layer: pipeline

Rules:
- Bind caller-supplied groups to existing patches, uses and ladder readings.
- Project the bound strip slots and junction contacts onto their oriented uses.
- No classification, segmentation or feature decisions. Fail on partial or
  ambiguous matches. Preserve caller order and refer to the original facts.
"""

from collections import defaultdict
from dataclasses import dataclass
from enum import Enum

from scaffold_core.ids import SourceEdgeId
from scaffold_core.layer_1_topology.build import selected_edge_incidence, selected_face_ids
from scaffold_core.layer_1_topology.model import Patch, PatchChain
from scaffold_core.layer_1_topology.queries import patch_chains_in_loop
from scaffold_core.layer_3_relations.model import PatchQuadLadderReading
from scaffold_core.layer_3_relations.patch_chain_incidence import build_chain_patch_chain_incidence_index
from scaffold_core.pipeline.context import PipelineContext


@dataclass(frozen=True)
class SideBinding:
    edge_id: SourceEdgeId
    use: PatchChain
    opposite: PatchChain | None
    neighbor: Patch | None


@dataclass(frozen=True)
class StripBinding:
    patch: Patch
    reading: PatchQuadLadderReading
    rail_a: tuple[SideBinding, ...]
    rail_b: tuple[SideBinding, ...]
    start: tuple[SideBinding, ...]
    end: tuple[SideBinding, ...]


@dataclass(frozen=True)
class ContactBinding:
    """One external pair. BOTH retains the strip's START sides followed by its END sides."""

    strip_index: int
    junction_index: int
    end: str
    sides: tuple[SideBinding, ...]


@dataclass(frozen=True)
class BevelBinding:
    strips: tuple[StripBinding, ...]
    junctions: tuple[Patch, ...]
    contacts: tuple[ContactBinding, ...]


class BevelChainKind(str, Enum):
    STRIP_SIDE = "STRIP_SIDE"
    STRIP_END = "STRIP_END"
    FREE_END = "FREE_END"
    JUNCTION_CONTACT = "JUNCTION_CONTACT"
    JUNCTION_BOUNDARY = "JUNCTION_BOUNDARY"


@dataclass(frozen=True)
class BevelChainRole:
    """A use may cover multiple slots. The edge range follows the bound strip on both sides."""

    use: PatchChain
    opposite: PatchChain | None
    edge_ids: tuple[SourceEdgeId, ...]
    role: BevelChainKind
    slot: str
    strip_index: int | None
    junction_index: int | None


def _contact_slots(binding):
    slots = {}
    for contact in binding.contacts:
        i, j = contact.strip_index, contact.junction_index
        if (type(i) is not int or type(j) is not int
                or not 0 <= i < len(binding.strips) or not 0 <= j < len(binding.junctions)):
            raise ValueError(f"BEVEL_JOIN_INCOMPLETE strip={i} junction={j}")
        strip = binding.strips[i]
        ends = {"START": strip.start, "END": strip.end}
        expected = []
        for slot in ("START", "END") if contact.end == "BOTH" else (contact.end,):
            if not ends.get(slot) or (i, slot) in slots:
                raise ValueError(f"BEVEL_JOIN_CONTACT strip={i} slot={slot}")
            slots[i, slot] = j
            expected.extend(ends[slot])
        if len(contact.sides) != len(expected) or any(a is not b for a, b in zip(contact.sides, expected)):
            raise ValueError(f"BEVEL_JOIN_CONTACT strip={i} junction={j}")
    return slots


def _side_ranges(topology, patch, sides):
    groups = defaultdict(list)
    for side in sides:
        groups[side.use.id].append(side)
    for group in groups.values():
        use, other = group[0].use, group[0].opposite
        chain = topology.chains.get(use.chain_id)
        edges = tuple(s.edge_id for s in group)
        covered = set(edges)
        if (use.patch_id != patch.id or topology.patch_chains.get(use.id) is not use
                or chain is None or len(covered) != len(edges) or not covered.issubset(chain.source_edge_ids)
                or (other is not None and (topology.patch_chains.get(other.id) is not other
                                           or other.chain_id != use.chain_id
                                           or other.orientation_sign == use.orientation_sign))
                or any(s.use is not use or s.opposite is not other
                       or (s.neighbor.id if s.neighbor else None) != (other.patch_id if other else None)
                       for s in group)):
            raise ValueError(f"BEVEL_JOIN_PARTIAL_SIDE {patch.id} {use.chain_id}")
        yield use, other, edges


def bevel_chain_roles(context: PipelineContext, binding: BevelBinding) -> tuple[BevelChainRole, ...]:
    """Read the binding before any join policy. A free end can still have an ordinary neighbour."""

    topology = context.topology_snapshot
    if topology is None:
        raise ValueError("BEVEL_BIND_CONTEXT missing topology")
    contacts = _contact_slots(binding)
    junctions = {patch.id: j for j, patch in enumerate(binding.junctions)}
    roles, covered = [], defaultdict(set)
    for i, strip in enumerate(binding.strips):
        for slot in ("RAIL_A", "RAIL_B", "START", "END"):
            j = contacts.get((i, slot))
            for use, other, edges in _side_ranges(topology, strip.patch, getattr(strip, slot.lower())):
                if (junctions.get(other.patch_id) if other else None) != j:
                    raise ValueError(f"BEVEL_JOIN_CONTACT strip={i} slot={slot}")
                if j is not None and covered[other.id].intersection(edges):
                    raise ValueError(f"BEVEL_JOIN_CONTACT strip={i} slot={slot}")
                if covered[use.id].intersection(edges):
                    raise ValueError(f"BEVEL_JOIN_PARTIAL_SIDE {strip.patch.id} {use.chain_id}")
                covered[use.id].update(edges)
                if j is None:
                    role = BevelChainKind.STRIP_SIDE if slot in ("RAIL_A", "RAIL_B") else BevelChainKind.FREE_END
                    roles.append(BevelChainRole(use, other, edges, role, slot, i, None))
                else:
                    roles.append(BevelChainRole(use, other, edges, BevelChainKind.STRIP_END, slot, i, j))
                    roles.append(BevelChainRole(other, use, edges, BevelChainKind.JUNCTION_CONTACT, slot, i, j))
                    covered[other.id].update(edges)

    # A junction can have perimeter beyond its contacts, including an ordinary seam.
    incidence = None
    for j, patch in enumerate(binding.junctions):
        for loop in patch.loop_ids:
            for use in patch_chains_in_loop(topology, loop):
                if use.patch_id != patch.id:
                    raise ValueError(f"BEVEL_BIND_EDGE_USE patch={patch.id} chain={use.chain_id}")
                run = topology.chains[use.chain_id].source_edge_ids[::use.orientation_sign]
                edges = tuple(e for e in run if e not in covered[use.id])
                if not edges:
                    continue
                if incidence is None:
                    incidence = build_chain_patch_chain_incidence_index(topology)
                others = [u for u in incidence[use.chain_id] if u is not use]
                if len(others) > 1:
                    raise ValueError(f"BEVEL_BIND_EDGE_USE patch={patch.id} chain={use.chain_id}")
                roles.append(BevelChainRole(use, others[0] if others else None, edges,
                                            BevelChainKind.JUNCTION_BOUNDARY, "", None, j))
    return tuple(roles)


def _exact_patches(groups, owner):
    used = set()
    for i, faces in enumerate(groups):
        if not isinstance(faces, frozenset) or not faces or not faces <= owner.keys():
            raise ValueError(f"BEVEL_BIND_FACE_SCOPE group={i}")
        if used.intersection(faces):
            raise ValueError(f"BEVEL_BIND_OVERLAP group={i}")
        used.update(faces)
        patch = owner[min(faces)]
        if any(owner[f] is not patch for f in faces):
            raise ValueError(f"BEVEL_BIND_PATCH_SPLIT group={i}")
        if faces != frozenset(patch.source_face_ids):
            raise ValueError(f"BEVEL_BIND_PATCH_PARTIAL group={i} patch={patch.id}")
        yield patch


def _match(reading, rails):
    """Return the four use lists in caller order. Both rails share a single column order."""

    kind, a, b, start, end = rails
    if reading.is_closed != (kind == "RING"):
        return None
    x, y = reading.rail_a_source_edge_ids, reading.rail_b_source_edge_ids
    p, q = reading.end_a_source_edge_ids, reading.end_b_source_edge_ids
    u, v = reading.rail_a_patch_chain_ids, reading.rail_b_patch_chain_ids
    s, t = reading.end_a_patch_chain_ids, reading.end_b_patch_chain_ids
    if a[0] in y:
        x, y, u, v = y, x, v, u
        p, q = p[::-1], q[::-1]
    if reading.is_closed:
        if start or end or a[0] not in x:
            return None
        i = x.index(a[0])
        x, y = x[i:] + x[:i], y[i:] + y[:i]
        if (a, b) != (x, y):
            x, y = x[:1] + x[:0:-1], y[:1] + y[:0:-1]
    elif start == q:
        x, y, p, q, s, t = x[::-1], y[::-1], q, p, t, s
    return (u, v, s, t) if (a, b, start, end) == (x, y, p, q) else None


def _reading(patch, readings, rails):
    if not isinstance(rails, tuple) or len(rails) != 5 or rails[0] not in ("OPEN", "RING"):
        raise ValueError(f"BEVEL_BIND_RAILS patch={patch.id}")
    if not all(isinstance(side, tuple) and all(isinstance(e, str) for e in side) for side in rails[1:]):
        raise ValueError(f"BEVEL_BIND_RAILS patch={patch.id}")
    edges = rails[1] + rails[2] + rails[3] + rails[4]
    if not rails[1] or not rails[2] or len(edges) != len(set(edges)):
        raise ValueError(f"BEVEL_BIND_RAILS patch={patch.id}")
    matches = [(r, uses) for r in readings if (uses := _match(r, rails)) is not None]
    if len(matches) != 1:
        code = "AMBIGUOUS" if matches else "MISMATCH"
        raise ValueError(f"BEVEL_BIND_LADDER_{code} patch={patch.id} matches={len(matches)}")
    return matches[0]


def _side(patch, edges, expected, uses, adjacent, topology):
    bound = []
    for edge in edges:
        both = uses[edge]
        own = [use for use in both if use.patch_id == patch.id]
        if (len(own) != 1 or len(both) > 2
                or sorted(use.patch_id for use in both) != sorted(adjacent.get(edge, ()))):
            raise ValueError(f"BEVEL_BIND_EDGE_USE patch={patch.id} edge={edge}")
        use = own[0]
        opposite = next((other for other in both if other is not use), None)
        if opposite and (opposite.chain_id != use.chain_id or opposite.orientation_sign == use.orientation_sign):
            raise ValueError(f"BEVEL_BIND_OPPOSITE patch={patch.id} edge={edge}")
        neighbor = topology.patches[opposite.patch_id] if opposite else None
        bound.append(SideBinding(edge, use, opposite, neighbor))
    if {side.use.id for side in bound} != set(expected):
        raise ValueError(f"BEVEL_BIND_SIDE_USES patch={patch.id} edges={edges}")
    return tuple(bound)


def _contacts(contacts, strips, junctions, adjacent):
    strip_index = {s.patch.id: i for i, s in enumerate(strips)}
    junction_index = {p.id: i for i, p in enumerate(junctions)}
    shared = defaultdict(set)
    for edge, owners in adjacent.items():
        if len(owners) < 2:
            continue
        strip_ids = {strip_index[p] for p in owners if p in strip_index}
        node_ids = {junction_index[p] for p in owners if p in junction_index}
        if len(strip_ids) > 1 or len(node_ids) > 1:
            raise ValueError(f"BEVEL_BIND_GROUP_SPLIT edge={edge}")
        if strip_ids and node_ids:
            shared[strip_ids.pop(), node_ids.pop()].add(edge)
    for k, entry in enumerate(contacts):
        if not isinstance(entry, tuple) or len(entry) != 3:
            raise ValueError(f"BEVEL_BIND_CONTACT_INPUT contact={k}")
        i, j, edges = entry
        if (type(i) is not int or type(j) is not int or not isinstance(edges, tuple)
                or not edges or not all(isinstance(e, str) for e in edges)):
            raise ValueError(f"BEVEL_BIND_CONTACT_INPUT contact={k}")
        contact = set(edges)
        if len(edges) != len(contact) or shared.pop((i, j), None) != contact:
            raise ValueError(f"BEVEL_BIND_CONTACT_EDGES strip={i} junction={j}")
        start, end = strips[i].start, strips[i].end
        if {s.edge_id for s in start} == contact:
            yield ContactBinding(i, j, "START", start)
        elif {s.edge_id for s in end} == contact:
            yield ContactBinding(i, j, "END", end)
        elif start and end and {s.edge_id for s in start + end} == contact:
            yield ContactBinding(i, j, "BOTH", start + end)
        else:
            raise ValueError(f"BEVEL_BIND_CONTACT_END strip={i} junction={j}")
    if shared:
        i, j = min(shared)
        raise ValueError(f"BEVEL_BIND_CONTACT_MISSING strip={i} junction={j}")


def bind_bevels(context: PipelineContext, *, strips, junctions, rails, contacts) -> BevelBinding:
    """Resolve external source IDs against the selection after the relation pass."""

    source, topology, relations = context.source_snapshot, context.topology_snapshot, context.relation_snapshot
    if source is None or topology is None or relations is None:
        raise ValueError("BEVEL_BIND_CONTEXT requires pass 1")
    if not all(isinstance(items, tuple) for items in (strips, junctions, rails, contacts)) or len(rails) != len(strips):
        raise ValueError("BEVEL_BIND_INPUT expected one rail tuple per strip")
    if not strips and not junctions and not contacts:
        return BevelBinding((), (), ())
    owner = {}
    for patch in topology.patches.values():
        for face in patch.source_face_ids:
            if face in owner:
                raise ValueError(f"BEVEL_BIND_PATCH_AMBIGUOUS face={face}")
            owner[face] = patch
    selected = selected_face_ids(source)
    if owner.keys() != set(selected) or not owner.keys() <= source.faces.keys():
        raise ValueError("BEVEL_BIND_SCOPE patch coverage differs from selection")
    incidence = selected_edge_incidence(source, selected)
    adjacent = {e: tuple(owner[f].id for f in faces) for e, faces in incidence.items()}
    patches = tuple(_exact_patches(strips + junctions, owner))
    bevel_ids = {p.id for p in patches}
    readings, uses = defaultdict(list), defaultdict(list)
    for relation in relations.patch_quad_ladder_relations:
        readings[relation.patch_id].extend(relation.readings)
    for use in topology.patch_chains.values():
        for edge in topology.chains[use.chain_id].source_edge_ids:
            uses[edge].append(use)
    result = []
    for patch, request in zip(patches, rails):
        reading, expected = _reading(patch, readings[patch.id], request)
        sides = tuple(_side(patch, edges, ids, uses, adjacent, topology) for edges, ids in zip(request[1:], expected))
        for side in sides[0] + sides[1]:
            if side.neighbor and side.neighbor.id in bevel_ids:
                raise ValueError(f"BEVEL_BIND_RAIL_NEIGHBOR patch={patch.id} edge={side.edge_id}")
        result.append(StripBinding(patch, reading, *sides))
    nodes = patches[len(strips):]
    return BevelBinding(tuple(result), nodes, tuple(_contacts(contacts, result, nodes, adjacent)))
