"""
Layer: tests

Rules:
- Exercise original G1 occurrences, G2 face fans and G3 side evidence together.
- Distinguish four uses, a right-corner candidate and a measured rectangle.
"""

from dataclasses import FrozenInstanceError, replace
from math import pi

import pytest

from scaffold_core.layer_3_relations.model import RunCornerKind
from scaffold_core.layer_3_relations.run_corners import run_corner_kind
from scaffold_core.pipeline.loop_sides import loop_sides
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.quad_ladders import _mesh
from scaffold_core.tests.test_layer_5_runtime import _load_capture


def _window(n=5, taper=0., shear=0.):
    # The narrow sides of an opening have returns, and the outer long sides have seams.
    width = n + 2
    xyz = {f"v{x}{y}": (x + (shear + (taper if x == width else 0.)) * y, y, 0.)
           for x in range(width + 1) for y in range(6)}
    faces = [
        (f"v{x}{y}", f"v{x+1}{y}", f"v{x+1}{y+1}", f"v{x}{y+1}")
        for x in range(width) for y in range(5) if y != 2 or x in (0, width - 1)
    ]
    seams = [(f"v{x}{y}", f"v{x+1}{y}") for x in range(width) for y in (1, 4)]
    for x in (1, width - 1):
        a, b = f"v{x}2", f"v{x}3"
        xyz[f"p{x}"] = x, 2.5, 1.
        seams.append((a, b))
        faces.append((b, a, f"p{x}") if x == 1 else (a, b, f"p{x}"))
    return run_pass_1_relations(run_pass_0(_mesh("opening", xyz, faces, seams)))


@pytest.mark.parametrize("n", [5, 7])
def test_window_on_tapered_wall(n):
    context = _window(n, taper=.05)
    top = context.topology_snapshot
    records = loop_sides(context)
    assert tuple(s.loop for s in records) == tuple(top.loops.values())
    for s in records:
        assert s.loop is top.loops[s.loop.id]
        assert tuple(u.id for u in s.uses) == s.loop.patch_chain_ids
        assert all(u is top.patch_chains[u.id] for u in s.uses)
        assert s.lengths == tuple(context.geometry_facts.chain_facts[u.chain_id].length for u in s.uses)
        assert s.angles == tuple(next(
            f.interior_angle_sum for f in context.geometry_facts.local_face_fan_facts.values()
            if (f.patch_id, f.vertex_id) == (u.patch_id, u.start_vertex_id)
        ) for u in s.uses)
        if len(s.uses) != 4:
            assert s.status == "OTHER_ARITY" and not s.rectangular and not s.opposites
    wall, opening = [s for s in records if s.status == "FOUR_SIDED"]
    assert wall.loop.patch_id == opening.loop.patch_id
    assert all(run_corner_kind(a) is RunCornerKind.RIGHT for a in wall.angles)
    assert not wall.rectangular and wall.reason == "OPPOSITE_LENGTH_MISMATCH"
    assert opening.rectangular and opening.angles == pytest.approx((1.5 * pi,) * 4)
    assert sorted(tuple(len(top.chains[u.chain_id].source_edge_ids) for u in pair)
                  for pair in opening.opposites) == [(1, 1), (n, n)]
    for i, (a, b) in enumerate(opening.opposites):
        assert a is opening.uses[i] and b is opening.uses[i + 2]
    with pytest.raises(FrozenInstanceError):
        opening.rectangular = False


def test_equal_opposites_and_right_candidates_do_not_prove_a_rectangle():
    wall, opening = [s for s in loop_sides(_window(shear=.01)) if s.status == "FOUR_SIDED"]
    for s in (wall, opening):
        assert s.lengths[:2] == pytest.approx(s.lengths[2:])
        assert all(run_corner_kind(a) is RunCornerKind.RIGHT for a in s.angles)
        assert not s.rectangular and s.reason == "NOT_ALL_RIGHT"


def test_artist_arch_uses_the_same_chain_as_a_surface_line_and_a_curve():
    context = run_pass_1_relations(run_pass_0(_load_capture("artist_arch_bevel.json")))
    by_patch = {s.loop.patch_id: s for s in loop_sides(context)}
    rim, front = by_patch["patch:seed:f85"], by_patch["patch:seed:f16"]
    assert rim.rectangular and rim.angles == pytest.approx((pi / 2,) * 4)
    assert {u.chain_id for u in rim.uses} & {u.chain_id for u in front.uses}
    assert front.status == "FOUR_SIDED" and not front.rectangular
    assert front.reason == "NOT_ONE_SURFACE_LINE"
    assert by_patch["patch:seed:f123"].reason == "NOT_ONE_SURFACE_LINE"
    # The other rim is a G3 line with small but measurable surface turns.
    assert by_patch["patch:seed:f0"].reason == "SIDE_TURNS"


@pytest.mark.parametrize("damage, reason", [
    ("missing", "SHAPE_UNRESOLVED"),
    ("partial", "SHAPE_UNRESOLVED"),
    ("ambiguous", "FAN_UNRESOLVED"),
    ("zero", "SIDE_DEGENERATE"),
])
def test_incomplete_or_degenerate_reading_is_local_and_named(damage, reason):
    context = _window()
    wall, opening = [s for s in loop_sides(context) if s.status == "FOUR_SIDED"]
    use = opening.uses[0]
    g, r = context.geometry_facts, context.relation_snapshot
    if damage == "ambiguous":
        fan, = [f for f in g.local_face_fan_facts.values()
                if f.patch_id == use.patch_id and f.vertex_id == use.start_vertex_id]
        g = replace(g, local_face_fan_facts={**g.local_face_fan_facts, "extra": replace(fan, id="extra")})
    elif damage == "zero":
        fact = g.chain_facts[use.chain_id]
        segments = (replace(fact.segments[0], length=0.),) + fact.segments[1:]
        g = replace(g, chain_facts={**g.chain_facts, use.chain_id: replace(fact, segments=segments)})
    else:
        pieces = r.patch_chain_shape_relations
        other = tuple(p for p in pieces if p.patch_chain_id != use.id)
        if damage == "partial":
            own, = [p for p in pieces if p.patch_chain_id == use.id]
            other += (replace(own, segment_indices=own.segment_indices[1:]),)
        r = replace(r, patch_chain_shape_relations=other)
    records = loop_sides(replace(context, geometry_facts=g, relation_snapshot=r))
    assert wall in records and wall.rectangular
    failed, = [s for s in records if s.loop is opening.loop]
    assert failed.uses == opening.uses and failed.lengths == opening.lengths
    assert failed.status == "UNRESOLVED" and failed.reason == reason
    assert not failed.rectangular and not failed.opposites
    assert (failed.angles[0] is None) == (damage == "ambiguous")
