"""
Layer: tests

Rules:
- Exercise a chamfered hole through the source, topology and belt passes.
- Preserve every original loop and occurrence. Reject incomplete routes.
"""

from dataclasses import replace

import pytest

from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.pipeline.belt_openings import belt_openings
from scaffold_core.pipeline.bevel_belts import inspect_bevel_belts
from scaffold_core.pipeline.bevel_binding import bind_bevels
from scaffold_core.pipeline.inspection import inspect_pipeline_context
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.strip_patches import _mesh
from scaffold_core.tests.test_bevel_belt_loops import _cube


def _window(omit=None, offset=0., with_binding=False):
    # Turn the cube inside out. Replace two opposite faces with annuli
    # extending outwards from the chamfer. Retain the original bevel marks.
    cube, marks = _cube(omit=omit)
    source = cube.source_snapshot
    points = {v: ref.position for v, ref in source.vertices.items()}
    faces = {f: ref.vertex_ids[::-1] for f, ref in source.faces.items()}
    for panel in ("base00", "base01"):
        inner = faces.pop(panel)
        for v in inner:
            x, y, z = points[v]
            points["z" + v] = (x, y * 3 + offset, z * 3)
        for a, b in zip(inner, inner[1:] + inner[:1]):
            faces["panel" + a] = (a, b, "z" + b, "z" + a)
    seams = [e.vertex_ids for e in source.edges.values()]
    context = run_pass_1_relations(run_pass_0(_mesh("window", points, faces, seams)))

    def edges(sides):
        return tuple(s.edge_id for s in sides)

    binding = bind_bevels(
        context, strips=tuple(frozenset(s.patch.source_face_ids) for s in marks.strips),
        junctions=tuple(frozenset(p.source_face_ids) for p in marks.junctions),
        rails=tuple(("OPEN", edges(s.rail_a), edges(s.rail_b), edges(s.start), edges(s.end))
                    for s in marks.strips),
        contacts=tuple((c.strip_index, c.junction_index, edges(c.sides)) for c in marks.contacts))
    return context, binding if with_binding else inspect_bevel_belts(context, binding)


def test_partial_outer_geometry_cannot_be_closed_by_an_implicit_chord():
    context, binding = _window(with_binding=True)
    graph = inspect_pipeline_context(context, "structure", binding=binding)["structure"]
    i, = (i for i, item in enumerate(graph["opening_observations"]) if item["status"] == "THROUGH_OPENING")
    item = graph["opening_observations"][i]
    assert {p for p, data in graph["patches"].items() if i in data["reveals"]} == set(item["reveals"])
    assert sum(i in data["openings"] for data in graph["patches"].values()) == 2
    facts = context.geometry_facts
    outer = next(f for f in facts.chain_facts.values() if len(f.segments) == 4)
    for segments in (outer.segments[:-1], outer.segments[::-1]):
        chains = dict(facts.chain_facts)
        chains[outer.chain_id] = replace(outer, segments=segments)
        broken = replace(context, geometry_facts=replace(facts, chain_facts=chains))
        pairs = inspect_bevel_belts(broken, binding)
        openings = belt_openings(broken, pairs)
        assert sum(o.status == "ENCLOSURE_UNRESOLVED" for o in openings) == 1
        assert not any(o.status == "THROUGH_OPENING" for o in openings)


def test_window_matches_original_panel_uses_by_reveal_even_when_g1_labels_both_outer():
    context, pairs = _window()
    top = context.topology_snapshot
    assert not context.diagnostics.has_blocking
    results = belt_openings(context, pairs)
    assert results[::-1] == belt_openings(context, pairs[::-1])
    assert len(results) == len(pairs) == 3 and all(o.pair is p for o, p in zip(results, pairs))
    opening, = (o for o in results if o.status == "THROUGH_OPENING")
    assert all(o.status == "NOT_INNER_CONTOUR" and not o.reveals and not o.sides
               for o in results if o is not opening)
    assert all(b.center.kind is BoundaryLoopKind.OUTER for b in opening.pair.belts)
    assert {p.source_face_ids[0] for p in opening.reveals} == {"base10", "base11", "base20", "base21"}
    assert len(opening.sides) == len(opening.reveals) == 4
    for i, (reveal, uses) in enumerate(zip(opening.reveals, opening.sides)):
        assert reveal is top.patches[opening.pair.supports[i].loop.patch_id]
        # Independent oracle: each panel edge must be on the same signed
        # side of the cube as its reveal, on opposite ends of the tunnel.
        axis, sign = map(int, reveal.source_face_ids[0][-2:])
        for use, belt in zip(uses, opening.pair.belts):
            assert use is top.patch_chains[use.id] and use.loop_id == belt.center.id
            segment, = context.geometry_facts.chain_facts[use.chain_id].segments
            assert all((point[axis] > 0) == sign for point in (segment.start_position, segment.end_position))
        assert uses[0].patch_id != uses[1].patch_id


@pytest.mark.parametrize("offset", (2., 9.))
def test_negative_projected_area_is_insufficient_when_loops_cross_or_are_disjoint(offset):
    context, pairs = _window(offset=offset)
    candidate, = (o for o in belt_openings(context, pairs)
                  if all(b.center_winding == "NEGATIVE" for b in o.pair.belts))
    assert candidate.status == "ENCLOSURE_UNRESOLVED" and not candidate.sides


def test_omitted_strip_keeps_both_broken_paths_visible():
    context, pairs = _window(omit="strip000")
    results = belt_openings(context, pairs)
    assert {"MISSING_RAIL", "OPEN_PAIR"} <= {o.status for o in results}
    assert all(not o.sides and not o.reveals for o in results)


def test_confirmed_centers_cannot_replace_missing_or_ambiguous_longitudinal_rails():
    context, pairs = _window()
    ring, = (p for p in pairs if p.belts[0].center_winding == "NEGATIVE")
    other = next(p for p in pairs if p is not ring)
    missing, = belt_openings(context, (ring,))
    assert missing.status == "MISSING_RAIL"
    ambiguous, = (o for o in belt_openings(context, pairs + (other,)) if o.pair is ring)
    assert ambiguous.status == "AMBIGUOUS_RAIL"
    assert all(o.status == "AMBIGUOUS_CENTER" for o in belt_openings(context, pairs + (ring,)) if o.pair is ring)


def test_partial_permuted_or_foreign_support_cannot_match():
    context, pairs = _window()
    ring, = (p for p in pairs if p.belts[0].center_winding == "NEGATIVE")
    a, b, *rest = ring.supports
    for supports, status in (
        ((a, b, *rest[:-1]), "INCOMPLETE_RING"),
        ((replace(a, second=b.second), b, *rest), "SUPPORT_MISMATCH"),
        ((replace(a, loop=replace(a.loop)), b, *rest), "SUPPORT_MISMATCH"),
    ):
        changed = replace(ring, supports=supports)
        result, = (o for o in belt_openings(context, tuple(changed if p is ring else p for p in pairs))
                   if o.pair is changed)
        assert result.status == status and not result.sides


def test_far_terminal_must_land_on_the_actual_panel_endpoint():
    context, pairs = _window()
    ring, = (p for p in pairs if p.belts[0].center_winding == "NEGATIVE")
    near = ring.supports[0].first.entry.outgoing.use
    pair, belt, step = next((p, b, s) for p in pairs for b in p.belts for s in b.steps
                            if s.incoming.rail is near)
    far = step.outgoing
    other = context.topology_snapshot.vertices[far.rail.start_vertex_id].source_vertex_ids[0]
    assert other != far.source_vertex_id
    ports = tuple(replace(port, source_vertex_id=other) if port is far else port for port in step.profile.ports)
    changed = replace(step, profile=replace(step.profile, ports=ports))
    broken = replace(belt, steps=tuple(changed if s is step else s for s in belt.steps))
    bad = replace(pair, belts=tuple(broken if b is belt else b for b in pair.belts))
    modified = tuple(bad if p is pair else p for p in pairs)
    result, = (o for o in belt_openings(context, modified) if o.pair is ring)
    assert result.status == "RAIL_MISMATCH" and not result.sides
