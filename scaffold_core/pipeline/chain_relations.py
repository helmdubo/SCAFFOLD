"""
Layer: pipeline

Rules:
- Index existing evidence by final PatchChain occurrence, before cuts or solve.
- A shared plane does not prove continuation. Opposite sides need not be parallel.
- Projected containment is independent of G1 loop order and does not prove a through opening.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from scaffold_core.constants import DEFAULT_FLOAT_EPSILON
from scaffold_core.ids import BoundaryLoopId, PatchChainId
from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.layer_2_geometry.measures import add, length, subtract
from scaffold_core.layer_3_relations.patch_chain_incidence import build_chain_patch_chain_incidence_index
from scaffold_core.pipeline.belt_openings import _enclosed
from scaffold_core.pipeline.bevel_belts import _projected_winding
from scaffold_core.pipeline.bevel_binding import BevelBinding
from scaffold_core.pipeline.context import PipelineContext

if TYPE_CHECKING:
    from scaffold_core.pipeline.inspection import ChainStructure


@dataclass(frozen=True)
class ChainRelations:
    """Continuation follows the walk. Spine indices address ChainStructure.spines."""

    previous: PatchChainId | None
    next: PatchChainId | None
    twin: PatchChainId | None
    twin_status: str
    twin_candidates: tuple[PatchChainId, ...]
    continues: tuple[PatchChainId, ...]
    ambiguous: tuple[PatchChainId, ...]
    common_support: tuple[PatchChainId, ...]
    orthogonal: tuple[PatchChainId, ...]
    parallel: tuple[PatchChainId, ...]
    opposite: PatchChainId | None
    across_bevel: tuple[PatchChainId, ...]
    spine: int | None
    ribs: tuple[PatchChainId, ...]
    rib_of: tuple[int, ...]
    outer_loops: tuple[BoundaryLoopId, ...]
    opening_loops: tuple[BoundaryLoopId, ...]
    through_opening: tuple[PatchChainId, ...]
    reason: str | None


def _parallel(first, second):
    """Compare entire G2 unit directions, allowing roundoff and reversed traversal."""
    a, b = first.chord_direction, second.chord_direction
    return (min(length(add(a, b)), length(subtract(a, b))) <= DEFAULT_FLOAT_EPSILON
            and all(length(subtract(s.direction, f.chord_direction)) <= DEFAULT_FLOAT_EPSILON
                    for f in (first, second) for s in f.segments))


def _across_bevel(top, binding):
    """A slot that is only part of a use cannot establish a whole-use relation."""
    def rail(sides):
        if not sides:
            return None
        use = sides[0].use
        edges = top.chains[use.chain_id].source_edge_ids
        if (top.patch_chains.get(use.id) is use
                and all(s.use is use and s.opposite is sides[0].opposite for s in sides)
                and len(sides) == len(edges) and {s.edge_id for s in sides} == set(edges)):
            return sides[0]
        return None

    across = defaultdict(set)
    for strip in binding.strips:
        a, b = rail(strip.rail_a), rail(strip.rail_b)
        if not a or not b or a.use is b.use:
            continue
        for x, y in ((a.use, b.use), (a.opposite, b.opposite)):
            if x is not None and y is not None:
                across[x.id].add(y.id)
                across[y.id].add(x.id)
    return across


def enclosed_loops(context: PipelineContext) -> dict[BoundaryLoopId, tuple[BoundaryLoopId, ...]]:
    """Require a unique exterior and a disjoint, enclosed contour in its patch projection."""
    top = context.topology_snapshot
    if top is None or context.geometry_facts is None:
        raise ValueError("ENCLOSED_LOOPS_REQUIRES_TOPOLOGY_AND_GEOMETRY")
    openings = {}
    for patch in top.patches.values():
        if len(patch.loop_ids) < 2:
            continue
        winding = {lid: _projected_winding(context, top.loops[lid]) for lid in patch.loop_ids
                   if top.loops[lid].kind is not BoundaryLoopKind.DEGRADED}
        positive = [lid for lid, sign in winding.items() if sign == "POSITIVE"]
        if len(positive) != 1:
            continue
        outer, = positive
        inner = tuple(lid for lid, sign in winding.items() if sign == "NEGATIVE"
                      and _enclosed(context, top.loops[lid], top.loops[outer]))
        if inner:
            openings[outer] = inner
    return openings


def chain_relations(
    context: PipelineContext, structure: ChainStructure, binding: BevelBinding | None = None,
) -> dict[PatchChainId, ChainRelations]:
    """Project every use, retaining the reason when a use belongs to no spine."""
    top = context.topology_snapshot
    if top is None or context.geometry_facts is None or context.relation_snapshot is None:
        raise ValueError("CHAIN_RELATIONS_REQUIRES_RELATIONS")
    incidence = build_chain_patch_chain_incidence_index(top)
    facts = context.geometry_facts.chain_facts
    previous, following, opposite, parallel, reasons = {}, {}, {}, {}, {}
    for sides in structure.loops:
        for i, use in enumerate(sides.uses):
            if sides.reason != "LOOP_INCOMPLETE":
                previous[use.id] = sides.uses[i - 1].id
                following[previous[use.id]] = use.id
            reasons[use.id] = sides.reason if sides.status == "UNRESOLVED" else sides.side_status[i]
        for a, b in sides.opposites:
            opposite[a.id], opposite[b.id] = b.id, a.id
            if reasons[a.id] == reasons[b.id] == "LINE" and _parallel(facts[a.chain_id], facts[b.chain_id]):
                parallel[a.id], parallel[b.id] = (b.id,), (a.id,)

    continues, ambiguous = defaultdict(set), defaultdict(set)
    common, orthogonal = defaultdict(set), defaultdict(set)
    for link in structure.links:
        a, b = link.before.id, link.after.id
        if a == b:
            continue
        if link.status == "CONTINUES":
            continues[a].add(b)
        for x, y in ((a, b), (b, a)):
            if link.status == "AMBIGUOUS":
                ambiguous[x].add(y)
            if link.plane.status in ("PLANAR", "COLLINEAR"):
                common[x].add(y)
            if link.status == "ORTHOGONAL":
                orthogonal[x].add(y)

    members, rib_of = {}, defaultdict(list)
    for i, spine in enumerate(structure.spines):
        for use in spine.uses:
            members[use.id] = i
        for rib in spine.ribs:
            rib_of[rib.id].append(i)
    across = _across_bevel(top, binding) if binding else {}
    openings = enclosed_loops(context)
    outer = {lid: (rim,) for rim, ids in openings.items() for lid in ids}
    through = defaultdict(set)
    for item in structure.openings:
        if item.status == "THROUGH_OPENING":
            for a, b in item.sides:
                through[a.id].add(b.id)
                through[b.id].add(a.id)
    result = {}
    for uid, use in top.patch_chains.items():
        peers = tuple(sorted(p.id for p in incidence[use.chain_id] if p.id != uid))
        twin = None
        if not peers:
            status = "BOUNDARY"
        elif len(peers) > 1:
            status = "AMBIGUOUS"
        elif top.patch_chains[peers[0]].orientation_sign == use.orientation_sign:
            status = "SAME_ORIENTATION"
        else:
            status, twin = "TWIN", peers[0]
        index = members.get(uid)
        reason = reasons.get(uid, "NO_LOOP_EVIDENCE") if index is None else None
        ribs = (r for r in orthogonal[uid] if index in rib_of[r] and top.patch_chains[r].loop_id == use.loop_id)
        result[uid] = ChainRelations(
            previous=previous.get(uid), next=following.get(uid), twin=twin, twin_status=status,
            twin_candidates=peers, continues=tuple(sorted(continues[uid])), ambiguous=tuple(sorted(ambiguous[uid])),
            common_support=tuple(sorted(common[uid])), orthogonal=tuple(sorted(orthogonal[uid])),
            parallel=parallel.get(uid, ()), opposite=opposite.get(uid), across_bevel=tuple(sorted(across.get(uid, ()))),
            spine=index, ribs=tuple(sorted(ribs)),
            rib_of=tuple(rib_of[uid]), outer_loops=outer.get(use.loop_id, ()),
            opening_loops=openings.get(use.loop_id, ()), through_opening=tuple(sorted(through[uid])),
            reason="NO_SPINE" if reason == "LINE" else reason,
        )
    return result
