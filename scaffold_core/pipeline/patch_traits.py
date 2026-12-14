"""
Layer: pipeline

Rules:
- Observe compatible traits on the original Patch, loops and PatchChain uses.
- Keep surface measurements distinct from spatial shape and bevel evidence.
- No cuts, feature decisions, guide selection or UV constraints.
"""

from __future__ import annotations

from dataclasses import replace
from math import isclose, pi
from typing import TYPE_CHECKING

from scaffold_core.constants import DEFAULT_FLOAT_EPSILON
from scaffold_core.ids import PatchChainId, PatchId
from scaffold_core.layer_2_geometry.measures import EPSILON, add, cross, dot, length, normalize, scale, subtract
from scaffold_core.layer_4_features.build import (
    STRIP_OPPOSITE_PAIRS, strip_candidates, strip_is_rail_pair, strip_long_sides_curved,
)
from scaffold_core.layer_4_features.model import FeatureInstanceStatus
from scaffold_core.pipeline.bevel_belts import _loop_points
from scaffold_core.pipeline.bevel_binding import BevelBinding
from scaffold_core.pipeline.chain_plane import measure_chain_plane
from scaffold_core.pipeline.chain_relations import ChainRelations, chain_relations
from scaffold_core.pipeline.context import PipelineContext

if TYPE_CHECKING:
    from scaffold_core.pipeline.inspection import ChainStructure


def _plane(context, patch):
    """Check the interior too: a domed patch can have a perfectly flat boundary."""
    facts = context.geometry_facts.patch_facts.get(patch.id)
    source = context.source_snapshot
    if source is None or not facts or facts.area <= EPSILON or not any(facts.normal):
        return None
    vertices = {v for f in patch.source_face_ids for v in source.faces[f].vertex_ids}
    offsets = [subtract(source.vertices[v].position, facts.centroid) for v in vertices]
    extent = max(map(length, offsets), default=0.)
    deviation = max((abs(dot(v, facts.normal)) for v in offsets), default=0.)
    if extent > EPSILON and deviation <= DEFAULT_FLOAT_EPSILON * extent:
        return dict(vertices=len(vertices), deviation=deviation, extent=extent)
    return None


def _outer(loops, relations):
    if len(loops) == 1:
        return loops[0]
    ids = {s.loop.id for s in loops}
    for sides in loops:
        if sides.uses and set(relations[sides.uses[0].id].opening_loops) == ids - {sides.loop.id}:
            return sides
    return None


def _coalesced_quad(context, sides, evidence):
    """A single closed use may include all four corners. Keep its segment offsets."""
    points = _loop_points(context, sides.loop)
    vectors = [normalize(subtract(p, points[i - 1])) for i, p in enumerate(points)]
    corners = tuple(i for i, v in enumerate(vectors)
                    if length(subtract(v, vectors[(i + 1) % len(points)])) > DEFAULT_FLOAT_EPSILON)
    if len(corners) != 4:
        return
    edges = [subtract(points[corners[(i + 1) % 4]], points[j]) for i, j in enumerate(corners)]
    directions = [normalize(e) for e in edges]
    turns = [cross(directions[i - 1], d) for i, d in enumerate(directions)]
    if not all(dot(turns[0], turn) > 0 for turn in turns):
        return
    parallel = [i for i in (0, 1) if length(add(directions[i], directions[i + 2])) <= DEFAULT_FLOAT_EPSILON]
    data = dict(loop=sides.loop.id, uses=sides.loop.patch_chain_ids, basis="COALESCED_LINE_SEGMENTS",
                corners=corners, lengths=tuple(map(length, edges)))
    if len(parallel) == 2 and all(abs(dot(directions[i - 1], d)) <= DEFAULT_FLOAT_EPSILON
                                  for i, d in enumerate(directions)):
        evidence["RECTANGLE"] = data
    if len(parallel) == 1:
        i = parallel[0]
        if not isclose(length(edges[i]), length(edges[i + 2]), rel_tol=DEFAULT_FLOAT_EPSILON):
            evidence["TRAPEZOID"] = dict(data, base_offsets=(corners[i], corners[i + 2]))


def _outline(context, sides, relations, evidence, ambiguities):
    planar = "PLANAR" in evidence
    if sides.status == "OTHER_ARITY" and planar and len(sides.uses) == 1:
        if sides.side_status[0] == "NOT_ONE_SURFACE_LINE":
            _coalesced_quad(context, sides, evidence)
        return
    if "SIDE_TURNS" in sides.side_status:
        ambiguities.append("SIDE_TURNS")
    if sides.status != "FOUR_SIDED" or any(s != "LINE" for s in sides.side_status):
        return
    if not all(0 < a < pi for a in sides.angles):
        return
    data = dict(loop=sides.loop.id, uses=sides.loop.patch_chain_ids, lengths=sides.lengths, angles=sides.angles)
    if sides.rectangular:
        evidence["RECTANGLE"] = dict(data, basis="SURFACE_RECTANGLE")
        return
    # On the surface, walk each leg between the bases. Its two interior
    # angles must be supplementary. A tolerant RIGHT label proves neither.
    parallel = []
    for i, (a, b) in enumerate(sides.opposites):
        if planar:
            if b.id in relations[a.id].parallel:
                parallel.append(i)
        elif all(abs(sides.angles[j] + sides.angles[(j + 1) % 4] - pi) <= DEFAULT_FLOAT_EPSILON
                 for j in (1 - i, 3 - i)):
            parallel.append(i)
    if len(parallel) == 1:
        i = parallel[0]
        if not isclose(sides.lengths[i], sides.lengths[i + 2], rel_tol=DEFAULT_FLOAT_EPSILON):
            evidence["TRAPEZOID"] = dict(data, bases=tuple(u.id for u in sides.opposites[i]),
                                         basis="PARALLEL_BASES" if planar else "SURFACE_TRAPEZOID")
            return
    ambiguities.append(sides.reason)


def _strip(candidate, sides, evidence, ambiguities):
    """Use the G4 rail test independently of the straightening option."""
    if (sides.reason not in ("SHAPE_UNRESOLVED", "NOT_ONE_SURFACE_LINE")
            or not strip_long_sides_curved(candidate)):
        return
    pairs = [pair for pair in STRIP_OPPOSITE_PAIRS if strip_is_rail_pair(candidate, pair)
             and all(sides.side_status[i] == "NOT_ONE_SURFACE_LINE" for i in pair)]
    if len(pairs) == 1:
        rails = pairs[0]
        evidence["STRIP"] = dict(loop=sides.loop.id, candidate=candidate.id,
                                 rails=tuple(sides.uses[i].id for i in rails),
                                 ends=tuple(u.id for i, u in enumerate(sides.uses) if i not in rails))
    elif pairs:
        ambiguities.append("MULTIPLE_RAIL_PAIRS")


# Relative fit residual of a measured section. This bounds evidence about
# the sampled profile, never a solver equality. Keep the actual error too.
_SECTION_RESIDUAL = 1e-3
# Every rectangle is cyclic. Require two further distinct samples beyond
# the three defining the circle, including after a longitudinal cut.
_MIN_SECTION_POINTS = 5


def _section(points, closed=False):
    """Fit a circle on three separated samples. Test every remaining sample."""
    if len(set(points)) < _MIN_SECTION_POINTS:
        return None
    start = points[0]
    offsets = tuple(subtract(p, start) for p in points)
    a = max(offsets, key=length)
    b = max(offsets, key=lambda v: length(cross(a, v)))
    area = cross(a, b)
    if length(area) <= DEFAULT_FLOAT_EPSILON * dot(a, a):
        return None
    normal = scale(area, 1. / length(area))
    # A cut ring may repeat its first vertex. Check the turns across the cut too.
    walk = offsets
    if points[0] == points[-1]:
        walk += offsets[1:2]
    elif closed:
        walk += offsets[:2]
    edges = [subtract(q, p) for p, q in zip(walk, walk[1:])]
    turns = [dot(normal, cross(u, v)) for u, v in zip(edges, edges[1:])]
    if min(turns) <= 0 <= max(turns):
        return None
    half = scale(a, .5)
    center = add(half, scale(cross(normal, a), .5 * (dot(b, b) - dot(a, b)) / length(area)))
    radius = length(center)
    # On a shallow arc the fitted radius can grow without bound. Limit the
    # error by the measured width perpendicular to the spanning chord.
    width = length(area) / length(a)
    residual = max(max(abs(length(subtract(v, center)) - radius), abs(dot(normal, v)))
                   for v in offsets) / min(radius, width)
    if residual <= _SECTION_RESIDUAL:
        return add(start, center), normal, radius, residual
    return None


def _profile(context, reading):
    """Use every G3 profile, checking interiors as well as both rails."""
    if len(reading.profile_vertex_ids) < _MIN_SECTION_POINTS or reading.shared_patch_chain_ids:
        return None
    source = context.source_snapshot
    rows = [tuple(source.vertices[v].position for v in row) for row in zip(*reading.profile_vertex_ids)]
    circles = [_section(row, reading.is_closed) for row in rows]
    clipped = ()
    if not all(circles):
        # A longitudinal cut can clip both ends. Only discount those two
        # samples if the original end uses together prove a single cut plane.
        ends = reading.end_a_patch_chain_ids + reading.end_b_patch_chain_ids
        if not ends or len(rows[0]) - 2 < _MIN_SECTION_POINTS:
            return None
        uses = tuple(context.topology_snapshot.patch_chains[k] for k in ends)
        if measure_chain_plane(context, uses).status != "PLANAR":
            return None
        rows = [row[1:-1] for row in rows]
        circles = [_section(row) for row in rows]
        if not all(circles):
            return None
        clipped = ends

    origin, axis, first, _ = circles[0]
    heights = tuple(dot(subtract(c, origin), axis) for c, _, _, _ in circles)
    height = heights[-1]
    if abs(height) <= EPSILON or any((b - a) * height <= 0 for a, b in zip(heights, heights[1:])):
        return None
    radii = tuple(r for _, _, r, _ in circles)
    shift = max(length(cross(subtract(c, origin), axis)) for c, _, _, _ in circles)
    error = max(abs(r - first - (radii[-1] - first) * z / height) for z, r in zip(heights, radii))
    # The corresponding samples must keep their angular station. Two circular
    # rims with a twist between them do not prove a cylinder or a cone.
    mismatch = max(length(subtract(subtract(p, center), scale(subtract(q, origin), radius / first))) / radius
                   for row, (center, _, radius, _) in zip(rows, circles) for p, q in zip(row, rows[0]))
    data = dict(rails=(reading.rail_a_patch_chain_ids, reading.rail_b_patch_chain_ids),
                sections=len(rows), radius_min=min(radii), radius_max=max(radii), center_shift=shift,
                radius_linearity_error=error, radial_residual=max(c[3] for c in circles),
                clipped_ends=clipped, station_residual=mismatch, relative_tolerance=_SECTION_RESIDUAL)
    tolerance = _SECTION_RESIDUAL * max(radii)
    if error > tolerance or shift > tolerance or clipped or mismatch > _SECTION_RESIDUAL:
        if len(rows) > 2 and max(radii) - min(radii) > tolerance:
            return "VARIABLE_RADIUS", data
        return None
    return ("CYLINDRICAL" if max(radii) - min(radii) <= tolerance else "CONICAL"), data


def patch_traits(
    context: PipelineContext, structure: ChainStructure, binding: BevelBinding | None = None,
    relations: dict[PatchChainId, ChainRelations] | None = None,
) -> dict[PatchId, dict]:
    """Return compatible observations and local uncertainty for every original patch."""
    top, geometry, g3 = context.topology_snapshot, context.geometry_facts, context.relation_snapshot
    if top is None or geometry is None or g3 is None:
        raise ValueError("PATCH_TRAITS_REQUIRES_RELATIONS")
    if relations is None:
        relations = chain_relations(context, structure, binding)
    loops = {s.loop.id: s for s in structure.loops}
    readings = {r.patch_id: r.readings for r in g3.patch_quad_ladder_relations}
    features = context.feature_snapshot
    if features:
        candidates = features.candidates
    else:
        # Pass 1 inspection may have incomplete geometry. Limit the G4
        # candidate scan to intact patches, keeping the original occurrences.
        complete = {p.id: p for p in top.patches.values()
                    if all(loops[lid].reason != "LOOP_INCOMPLETE" and "SIDE_INCOMPLETE" not in loops[lid].side_status
                           for lid in p.loop_ids)}
        candidates = strip_candidates(replace(top, patches=complete), geometry, g3)
    strips = {c.patch_id: c for c in candidates}
    bevels = {b.patch_id: b for b in features.bevels} if features else {}
    bound = {}
    if binding:
        bound.update((s.patch.id, ("BEVEL_STRIP", i)) for i, s in enumerate(binding.strips))
        bound.update((p.id, ("BEVEL_JUNCTION", i)) for i, p in enumerate(binding.junctions))
    result = {}
    for patch in top.patches.values():
        pid = patch.id
        evidence, ambiguities = {}, []
        sides = tuple(loops[lid] for lid in patch.loop_ids)
        ambiguities.extend(s.reason for s in sides if s.status == "UNRESOLVED")
        plane = _plane(context, patch)
        if plane:
            evidence["PLANAR"] = plane
        outer = _outer(sides, relations)
        if outer:
            if plane and len(sides) > 1:
                evidence["PLANAR_WITH_OPENINGS"] = dict(outer=outer.loop.id,
                                                        openings=relations[outer.uses[0].id].opening_loops)
            _outline(context, outer, relations, evidence, ambiguities)
            if pid in strips:
                _strip(strips[pid], outer, evidence, ambiguities)
        profiles = []
        for reading in readings.get(pid, ()):
            if reading.is_closed and len(sides) == 2:
                evidence["BAND"] = dict(loops=patch.loop_ids, rails=(reading.rail_a_patch_chain_ids,
                                                                    reading.rail_b_patch_chain_ids))
            if not plane and context.source_snapshot:
                profile = _profile(context, reading)
                if profile:
                    profiles.append(profile)
        if len(profiles) == 1:
            tag, data = profiles[0]
            evidence[tag] = data
            if tag == "VARIABLE_RADIUS":
                ambiguities.append("NO_UNIFORM_CONE")
        elif profiles:
            ambiguities.append("MULTIPLE_SECTION_FAMILIES")
        if len(sides) > 1 and not outer and "BAND" not in evidence:
            ambiguities.append("ENCLOSURE_UNRESOLVED")
        if pid in bound:
            tag, i = bound[pid]
            evidence[tag] = dict(source="BINDING", index=i)
        elif pid in bevels:
            b = bevels[pid]
            if b.status is FeatureInstanceStatus.ACCEPTED:
                evidence[b.kind.value] = dict(source=b.source.value, instance=b.id)
            elif b.suppression_reason:
                ambiguities.append(b.suppression_reason.name)
        if not evidence and not ambiguities:
            ambiguities.append("NO_SUPPORTED_TRAIT")
        result[pid] = dict(tags=tuple(evidence), evidence=evidence, ambiguities=tuple(dict.fromkeys(ambiguities)))
    return result
