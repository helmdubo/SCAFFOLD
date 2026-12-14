"""
Layer: pipeline

Rules:
- Aggregate complete PatchChain occurrences using pre-solve evidence only.
- A contour row is not proof of a window. Only related panels share a group.
- No selection of cuts or assignment of UV axes.
"""

from collections import defaultdict
from dataclasses import dataclass
from math import ulp

from scaffold_core.ids import PatchChainId
from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.layer_2_geometry.measures import cross, dot, normalize
from scaffold_core.pipeline.bevel_belts import _loop_points, _projected_winding
from scaffold_core.pipeline.surface_paths import paired_sections
from scaffold_core.user_filters.model import PatchClass


@dataclass(frozen=True)
class Compound:
    kind: str
    members: tuple[PatchChainId, ...]
    levels: tuple[tuple[float, float], ...] = ()


def _facade_rows(context, patch, relations, up):
    """Use measured sill and head levels together, within one supporting panel."""
    top = context.topology_snapshot
    across = normalize(cross(up, context.geometry_facts.patch_facts[patch.id].normal))
    samples = []
    extent = 0.
    for lid in patch.loop_ids:
        loop = top.loops[lid]
        if loop.kind is BoundaryLoopKind.DEGRADED or not loop.patch_chain_ids:
            continue
        link = relations[loop.patch_chain_ids[0]]
        if link.opening_loops:
            continue
        sign = _projected_winding(context, loop)
        if sign == "UNRESOLVED":
            continue
        points = _loop_points(context, loop)
        heights = [dot(p, up) for p in points]
        span = [dot(p, across) for p in points]
        if min(heights) < max(heights) and min(span) < max(span):
            extent = max(extent, max(abs(x) for p in points for x in p))
            samples.append((min(heights), max(heights), sign, bool(link.outer_loops),
                            (min(span), max(span), loop.patch_chain_ids)))

    # Bound arithmetic noise from rotating and projecting two points. Anchor
    # each class on its first value, so a chain of near misses cannot grow it.
    levels = {}
    for h in sorted({x for sample in samples for x in sample[:2]}):
        if not levels or h - anchor > 8 * ulp(extent):
            anchor = h
        levels[h] = anchor
    rows = defaultdict(list)
    for low, high, sign, enclosed, column in samples:
        if levels[low] < levels[high]:
            rows[levels[low], levels[high], sign, enclosed].append(column)

    # Reuse only complete, disjoint rows.
    runs = []
    for (low, high, _, enclosed), columns in sorted(rows.items()):
        if len(columns) < 2:
            continue
        columns.sort()
        if any(a[1] >= b[0] for a, b in zip(columns, columns[1:])):
            continue
        uses = tuple(u for _, _, ids in columns for u in ids)
        row = Compound("OPENING_ROW" if enclosed else "CONTOUR_ROW", uses, ((low, high),))
        yield row
        runs.append((low, high, row, columns))
    for (_, top_a, a, left), (base_b, _, b, right) in zip(runs, runs[1:]):
        if (top_a < base_b and a.kind == b.kind and len(left) == len(right)
                and all(max(x[0], y[0]) < min(x[1], y[1]) for x, y in zip(left, right))):
            yield Compound("STACKED_ROWS", a.members + b.members, a.levels + b.levels)


def compound_structures(context, graph, relations, traits):
    """Both a quilt decision and this view use the very same transverse sections."""
    filters = context.filter_snapshot
    vertical = {c.patch_id for c in filters.patch_classes
                if c.patch_class is PatchClass.VERTICAL} if filters else set()
    bands = {}
    for first, second, rows in paired_sections(graph):
        uses = tuple(u.id for r in rows for u in (r.first, r.end, r.second, r.start))
        wall = all(r.first.patch_id in vertical for r in rows)
        closed = first.status == "CLOSED"
        kind = ("WALL_BELT" if closed else "WALL_RUN") if wall else ("CLOSED_BAND" if closed else "PANEL_RUN")
        yield Compound(kind, uses)
        if wall and closed:
            for rail in (first, second):
                stations = frozenset(u.id for u in rail.uses)
                other = frozenset(relations[u].twin for u in stations)
                if other in bands and bands[other] != uses:
                    yield Compound("STACKED_BELTS", bands[other] + uses)
                bands[stations] = uses

    for pair in graph.belts:
        if pair.status not in ("PAIRED", "OPEN_PAIR") or not pair.supports:
            continue
        members = {}
        for belt in pair.belts:
            for step in belt.steps:
                for u in (step.incoming.use, step.profile.end_use, step.outgoing.use):
                    if u is not None:
                        members[u.id] = None
        if members:
            yield Compound("BEVEL_TRANSITION", tuple(members))

    if filters and filters.options.world_up:
        up = normalize(filters.options.world_up)
        for patch in context.topology_snapshot.patches.values():
            if (patch.id in vertical and len(patch.loop_ids) >= 2
                    and not {"BEVEL_STRIP", "BEVEL_JUNCTION", "BAND"}.intersection(traits[patch.id]["tags"])):
                yield from _facade_rows(context, patch, relations, up)
