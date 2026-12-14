"""
Layer: pipeline

Rules:
- Trace both sides of a pitched panel together, using whole PatchChain occurrences.
- Only the ordinary class split at a proven pair of supports may yield.
- Propose a trial through SeamDirectives. G5 still decides every stitch.
"""

from collections import Counter
from dataclasses import dataclass, replace

from scaffold_core.core.diagnostics import Diagnostic, DiagnosticSeverity
from scaffold_core.ids import ChainId, PatchId, SourceEdgeId
from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.layer_2_geometry.measures import cross, dot
from scaffold_core.layer_3_relations.model import PatchChainShapeKind
from scaffold_core.layer_5_runtime.islands import QuiltTopology
from scaffold_core.layer_5_runtime.pins import SolveResult
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.user_filters.model import (
    RULE_VERTICAL_APART_FROM_HORIZONTAL, PatchClass, SeamDirective, SeamDirectiveKind,
)


@dataclass(frozen=True)
class SlopeBand:
    centre_patch_id: PatchId
    patch_ids: tuple[PatchId, ...]
    rail_paths: tuple[tuple[ChainId, ...], ...]
    split_chain_ids: tuple[ChainId, ...]
    released_chain_ids: tuple[ChainId, ...]
    stitch_chain_ids: tuple[ChainId, ...]
    axis_source_edge_ids: tuple[SourceEdgeId, ...]
    split_source_edge_ids: tuple[SourceEdgeId, ...]
    stitch_source_edge_ids: tuple[SourceEdgeId, ...]


def _candidates(context, seams, rules):
    top, rel, filters = context.topology_snapshot, context.relation_snapshot, context.filter_snapshot
    up = filters.options.world_up
    classes = {c.patch_id: c.patch_class for c in filters.patch_classes
               if not c.is_bevel and c.angle_degrees is not None}
    primary = {p: a.primary_alignment_class_id for p, a in rel.patch_axes.items()}
    alignment = {m: a.id for a in rel.alignment_classes for m in a.member_directional_evidence_ids}
    lines = {s.patch_chain_id for s in rel.patch_chain_shape_relations
             if s.kind is PatchChainShapeKind.SURFACE_LINE
             and len(s.segment_indices) == len(top.chains[s.chain_id].source_edge_ids)}
    runs = {e.patch_chain_id: e for e in rel.patch_chain_directional_evidence
            if e.patch_chain_id in lines and e.id in alignment
            and set(e.source_edge_ids) == set(top.chains[e.parent_chain_id].source_edge_ids)}
    twin = {}
    for seam in seams.values():
        a, b = top.patch_chains[seam.first_patch_chain_id], top.patch_chains[seam.second_patch_chain_id]
        if (a.patch_id != b.patch_id and a.orientation_sign != b.orientation_sign
                and all(top.patches[u.patch_id].loop_ids == (u.loop_id,)
                        and top.loops[u.loop_id].kind is not BoundaryLoopKind.DEGRADED for u in (a, b))):
            twin[a.id], twin[b.id] = b, a

    def step(use, offset):
        loop = top.loops[use.loop_id].patch_chain_ids
        return top.patch_chains[loop[(use.position_in_loop + offset) % len(loop)]]

    def family(use):
        return alignment[runs[use.id].id] if use.id in runs else None

    def edges(chains):
        return tuple(e for k in chains for e in top.chains[k].source_edge_ids)

    def trace(left, right):
        centre = left.patch_id
        axes = family(left), family(right)
        if None in axes or axes[0] == axes[1] or primary.get(centre) is None or primary[centre] in axes:
            return
        members, rows, transverse = [], [], []
        while left.id in twin and right.id in twin:
            if ((family(left), family(right)) != axes or left.end_vertex_id is None
                    or left.end_vertex_id != right.start_vertex_id):
                return
            # The boundary walk climbs one side and descends the other.
            a, b = runs[left.id].direction, runs[right.id].direction
            if not (dot(a, up) > 0 > dot(b, up) and dot(cross(a, up), cross(b, up)) > 0):
                return
            first, second = twin[left.id], twin[right.id]
            pair = first.patch_id, second.patch_id
            if (len(set(pair)) != 2 or centre in pair or set(pair).intersection(members)
                    or (family(first), family(second)) != axes or tuple(primary.get(p) for p in pair) != axes):
                return
            # Every step must share the same transverse end, even when its
            # profile turns and cannot be used as a directional support.
            end = step(first, -1)
            if twin.get(end.id) != step(second, 1) or end.chain_id in rules:
                return
            row = left.chain_id, right.chain_id
            if all(classes.get(p) is PatchClass.HORIZONTAL for p in pair):
                if (not rows or family(end) is None or family(end) in axes or family(twin[end.id]) != family(end)
                        or any(k not in rules or rules[k].kind is not SeamDirectiveKind.SPLIT
                               or rules[k].rule != RULE_VERTICAL_APART_FROM_HORIZONTAL for k in row)):
                    return
                rows.append(row)
                rails = sorted(row, key=lambda k: seams[k].shared_length, reverse=True)
                # The last transverse end connects the two sides. Every earlier
                # end closes a cycle and could displace a longitudinal stitch.
                splits = (*rows[0], *transverse)
                stitches = tuple(k for both in rows[1:] for k in both) + (end.chain_id,)
                return SlopeBand(
                    centre, tuple(members) + pair, tuple(zip(*rows)), splits, row,
                    stitches, edges(rails), edges(splits), edges(stitches),
                )
            if (any(k in rules for k in row) or any(classes.get(p) is not PatchClass.VERTICAL for p in pair)
                    or any(len(top.loops[u.loop_id].patch_chain_ids) != 4 for u in (first, second))):
                return
            members.extend(pair)
            rows.append(row)
            transverse.append(end.chain_id)
            left, right = step(first, 2), step(second, 2)

    for uid in twin:
        use = top.patch_chains[uid]
        if classes.get(use.patch_id) is PatchClass.VERTICAL and use.chain_id not in rules:
            band = trace(use, step(use, 1))
            if band:
                yield band


def plan_slope_bands(context: PipelineContext) -> tuple[PipelineContext, tuple[SlopeBand, ...]]:
    """Replace only the competing class cuts, leaving overlapping proposals unresolved."""
    filters = context.filter_snapshot
    if not filters or not filters.options.world_up or not filters.directives:
        return context, ()
    seams = {a.chain_id: a for a in context.relation_snapshot.patch_adjacencies.values()}
    rules = {d.chain_id: d for d in filters.directives}
    proposals = tuple(_candidates(context, seams, rules))
    if not proposals:
        return context, ()
    counts = Counter(p for b in proposals for p in (b.centre_patch_id, *b.patch_ids))
    bands, diagnostics = [], []
    for b in proposals:
        scope = (b.centre_patch_id, *b.patch_ids)
        if any(counts[p] > 1 for p in scope):
            diagnostics.append(Diagnostic(
                "SLOPE_BAND_AMBIGUOUS", DiagnosticSeverity.INFO,
                "Competing pitched bands share a patch. Original cuts retained.",
                "pipeline.slope_bands", scope, {"rail_paths": b.rail_paths},
            ))
            continue
        bands.append(b)
        for k in b.released_chain_ids:
            del rules[k]
        for k in b.split_chain_ids:
            a = seams[k]
            reason = ("Pitched band ends at transverse panel"
                      if b.centre_patch_id in (a.first_patch_id, a.second_patch_id)
                      else "Pitched band cuts a redundant transverse contact")
            rules[k] = SeamDirective(k, a.first_patch_id, a.second_patch_id, SeamDirectiveKind.SPLIT, reason)
    snapshot = replace(filters, directives=tuple(rules.values()), diagnostics=filters.diagnostics + tuple(diagnostics))
    return replace(context, filter_snapshot=snapshot, diagnostics=context.diagnostics.extend(diagnostics)), tuple(bands)


def slope_axes(bands: tuple[SlopeBand, ...], topology: QuiltTopology) -> dict[str, tuple[SourceEdgeId, ...]]:
    """Resolve orientation supports on the chosen tree and cuts before solving."""
    if not bands:
        return {}
    assembly = topology.assembly
    islands = {q.id: q for q in assembly.islands}
    decisions = {d.chain_id: d.accepted for d in assembly.decisions}
    cuts = set(topology.uv_cut_chain_ids)
    axes = {}
    for band in bands:
        centre = islands.get(assembly.island_by_patch_id.get(band.centre_patch_id))
        if centre is None or centre.patch_ids != (band.centre_patch_id,) or centre.stitched_chain_ids:
            raise ValueError("SLOPE_BAND_CENTRE_ATTACHED")
        quilt = islands.get(assembly.island_by_patch_id.get(band.patch_ids[0]))
        if (quilt is None or quilt.id in axes or set(quilt.patch_ids) != set(band.patch_ids)
                or any(assembly.island_by_patch_id.get(p) != quilt.id for p in band.patch_ids)):
            raise ValueError("SLOPE_BAND_MEMBERSHIP")
        stitches, splits = set(band.stitch_chain_ids), set(band.split_chain_ids)
        if (set(quilt.stitched_chain_ids) != stitches or not stitches <= topology.stitched_chain_ids
                or stitches & cuts or topology.uv_cut_source_edge_ids.intersection(band.stitch_source_edge_ids)
                or any(decisions.get(k) is not True for k in stitches)):
            raise ValueError("SLOPE_BAND_STITCH_MISMATCH")
        if (not splits <= cuts or splits & topology.stitched_chain_ids
                or not set(band.split_source_edge_ids) <= topology.uv_cut_source_edge_ids
                or any(decisions.get(k) is not False for k in splits)):
            raise ValueError("SLOPE_BAND_SPLIT_MISMATCH")
        axes[quilt.id] = band.axis_source_edge_ids
    return axes


def check_slope_frames(bands: tuple[SlopeBand, ...], result: SolveResult) -> None:
    """Validate the solved frames without reconsidering cuts or orientation supports."""
    if not bands:
        return
    if result.axis_parallel_violations or result.seam_length_mismatches:
        raise ValueError("SLOPE_BAND_INVALID_SKELETON")
    affected = {result.assembly.island_by_patch_id.get(p) for b in bands for p in (b.centre_patch_id, *b.patch_ids)}
    frames = {s.island_id: s for s in result.skeletons}
    if any(i not in frames or frames[i].node_frame_mismatches or frames[i].rail_frame_conflicts for i in affected):
        raise ValueError("SLOPE_BAND_FRAME_CONFLICT")
