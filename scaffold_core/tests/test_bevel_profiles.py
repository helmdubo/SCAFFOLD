"""
Layer: tests

Rules:
- Exercise physical strip ends on real G1-G3 snapshots.
- Vary geometry and label order independently. An unresolved end has no links.
"""

from dataclasses import FrozenInstanceError, replace
from math import radians, tan

import pytest

from scaffold_core.pipeline.bevel_binding import BevelChainKind, bevel_chain_roles, bind_bevels
from scaffold_core.pipeline.bevel_profiles import bevel_profiles
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.quad_ladders import _mesh, make_quad_grid_source, make_quad_ring_source


def _strip(pitches=(0., 3., 5., 0.), *, swap=False, reverse=False, junction=True, collapse=None):
    # Two strip faces between two supports. The bottom contact is one
    # two-edge use with a turn at its interior vertex.
    points = {}
    x = z = 0.
    for i, width in enumerate((0., 1., .15, .15, 1.)):
        if i:
            z += width * tan(radians(pitches[i - 1]))
        x += width
        for j in (0, 1):
            points[f"v{i}{j}"] = x, 0., z + j * 2
    points["j"] = 1.15, 0., -1.
    if collapse:
        points[collapse[0]] = points[collapse[1]]
    faces = [(f"v{i}0", f"v{i + 1}0", f"v{i + 1}1", f"v{i}1") for i in range(4)]
    faces.append(("v30", "v20", "v10", "j"))
    seams = (("v10", "v11"), ("v30", "v31"), ("v10", "v20"), ("v20", "v30"))
    ctx = run_pass_1_relations(run_pass_0(_mesh("profile", points, faces, seams)))
    a, b, lo, hi = ("e1",), ("e8",), ("e4", "e7"), ("e6", "e9")
    if swap:
        a, b, lo, hi = b, a, lo[::-1], hi[::-1]
    rails = ("OPEN", a, b, hi, lo) if reverse else ("OPEN", a, b, lo, hi)
    binding = bind_bevels(ctx, strips=(frozenset(("f1", "f2")),), rails=(rails,),
                          junctions=(frozenset(("f4",)),) if junction else (),
                          contacts=((0, 0, lo),) if junction else ())
    return ctx, binding


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_oriented_ports_and_all_profile_vertices_follow_the_binding(swap, reverse):
    ctx, binding = _strip(swap=swap, reverse=reverse)
    roles = bevel_chain_roles(ctx, binding)
    profiles = bevel_profiles(ctx, binding)
    assert profiles == bevel_profiles(ctx, binding, roles=reversed(roles))
    assert [p.slot for p in profiles] == ["START", "END"]
    bottom, top = profiles[::-1] if reverse else profiles
    step = -1 if swap else 1
    assert bottom.edge_ids == ("e4", "e7")[::step]
    assert top.edge_ids == ("e6", "e9")[::step]
    assert bottom.junction_id == binding.junctions[0].id and top.junction_id is None
    assert bottom.turns == pytest.approx(tuple(map(radians, (-3., -2., 5.)[::step])))
    assert top.turns == pytest.approx(tuple(-a for a in bottom.turns))
    strip, = binding.strips
    for j, p in enumerate((bottom, top)):
        assert p.status == "MEASURED" and p.strip_id == strip.patch.id
        assert len(p.ports) == 2
        for i, port, rail in zip((1, 3)[::step], p.ports, (strip.rail_a, strip.rail_b)):
            assert port.rail is rail[0].opposite
            assert port.use.patch_id == port.rail.patch_id != p.strip_id
            assert port.use.loop_id == port.rail.loop_id and port.use.id != port.rail.id
            assert port.use is ctx.topology_snapshot.patch_chains[port.use.id]
            assert port.source_vertex_id == f"v{i}{j}"
            vertex = {"START": port.use.start_vertex_id, "END": port.use.end_vertex_id}[port.endpoint]
            assert port.source_vertex_id in ctx.topology_snapshot.vertices[vertex].source_vertex_ids
    with pytest.raises(FrozenInstanceError):
        bottom.ports[0].endpoint = "END"
    with pytest.raises(FrozenInstanceError):
        top.turns = ()


@pytest.mark.parametrize(("pitches", "turns"), [
    ((0, 0, 0, 0), (0, 0, 0)),
    ((-4, -4, -4, -4), (0, 0, 0)),
    ((0, 3, 6, 9), (-3, -3, -3)),
    ((0, 3, 3, 0), (-3, 0, 3)),
])
def test_equal_or_cancelling_turns_are_never_replaced_by_a_sum(pitches, turns):
    bottom, top = bevel_profiles(*_strip(pitches, junction=False))
    assert bottom.junction_id is top.junction_id is None
    assert bottom.turns == pytest.approx(tuple(map(radians, turns)))
    assert top.turns == pytest.approx(tuple(-a for a in bottom.turns))


def test_support_turns_follow_its_oriented_use_independent_of_the_port_or_chain_direction():
    ctx, binding = _strip((13, -3, 6, -21))
    bottom, top = bevel_profiles(ctx, binding)
    for p in (bottom, top):
        assert p.ports[0].inner_turns == pytest.approx((radians(-77), radians(-103)))
        assert p.ports[1].inner_turns == pytest.approx((radians(-111), radians(-69)))
    # Reverse the physical Chain while preserving the support's loop walk.
    model, geom = ctx.topology_snapshot, ctx.geometry_facts
    use = bottom.ports[0].use
    chain, facts = model.chains[use.chain_id], geom.chain_facts[use.chain_id]
    flipped = replace(chain, start_vertex_id=chain.end_vertex_id, end_vertex_id=chain.start_vertex_id,
                      source_edge_ids=chain.source_edge_ids[::-1])
    reverse = replace(use, orientation_sign=-use.orientation_sign)
    model = replace(model, chains={**model.chains, chain.id: flipped}, patch_chains={**model.patch_chains, use.id: reverse})
    run = replace(facts, source_vertex_run=facts.source_vertex_run[::-1])
    geom = replace(geom, chain_facts={**geom.chain_facts, chain.id: run})
    other = bevel_profiles(replace(ctx, topology_snapshot=model, geometry_facts=geom), binding)
    assert [p.ports[0].inner_turns for p in other] == [p.ports[0].inner_turns for p in (bottom, top)]


@pytest.mark.parametrize("change", ["missing", "duplicate", "wrong_endpoint", "truncated"])
def test_unknown_inner_support_turns_leave_the_end_measurement_intact(change):
    ctx, binding = _strip()
    bottom, top = bevel_profiles(ctx, binding)
    geom = ctx.geometry_facts
    if change in ("wrong_endpoint", "truncated"):
        cid = bottom.ports[0].use.chain_id
        facts = geom.chain_facts[cid]
        path = facts.source_vertex_run
        run = replace(facts, source_vertex_run=path[::-1] if change == "wrong_endpoint" else (path[0], path[-1]))
        geom = replace(geom, chain_facts={**geom.chain_facts, cid: run})
    else:
        fans = dict(geom.local_face_fan_facts)
        fan = next(f for f in fans.values() if f.source_vertex_id == "v01")
        if change == "missing":
            del fans[fan.id]
        else:
            fans["extra"] = replace(fan, id="extra")
        geom = replace(geom, local_face_fan_facts=fans)
    changed = bevel_profiles(replace(ctx, geometry_facts=geom), binding)
    for p, original in zip(changed, (bottom, top)):
        assert p.status == "MEASURED" and p.turns == original.turns
        assert p.ports[0].inner_turns is None
        assert p.ports[1] == original.ports[1]


@pytest.mark.parametrize("change", ["missing", "duplicate", "nonfinite"])
def test_an_unresolved_interior_fan_invalidates_just_its_own_end(change):
    ctx, binding = _strip()
    geometry = ctx.geometry_facts
    fans = dict(geometry.local_face_fan_facts)
    fan = next(f for f in fans.values() if f.patch_id == binding.strips[0].patch.id and f.source_vertex_id == "v20")
    if change == "missing":
        del fans[fan.id]
    elif change == "duplicate":
        fans["extra"] = replace(fan, id="extra")
    else:
        fans[fan.id] = replace(fan, interior_angle_sum=float("nan"))
    changed = replace(ctx, geometry_facts=replace(geometry, local_face_fan_facts=fans))
    bottom, top = bevel_profiles(changed, binding)
    assert bottom.status == "FAN_UNRESOLVED" and not bottom.ports and not bottom.turns
    assert top == bevel_profiles(ctx, binding)[1]


@pytest.mark.parametrize("index", [None, -1, 999, False])
def test_external_role_requires_a_valid_strip_index(index):
    ctx, binding = _strip()
    roles = bevel_chain_roles(ctx, binding)
    side = next(r for r in roles if r.role is BevelChainKind.STRIP_SIDE)
    changed = tuple(replace(r, strip_index=index) if r is side else r for r in roles)
    with pytest.raises(ValueError, match="^BEVEL_PROFILE_STRIP_INDEX$"):
        bevel_profiles(ctx, binding, roles=changed)


def test_partial_or_mislabelled_contacts_cannot_be_measured_as_free_ends():
    ctx, binding = _strip()
    roles = bevel_chain_roles(ctx, binding)
    role = next(r for r in roles if r.role == BevelChainKind.STRIP_END)
    for changed, reason in [(replace(role, edge_ids=role.edge_ids[:1]), "PROFILE_UNRESOLVED"),
                            (replace(role, role=BevelChainKind.FREE_END, junction_index=None), "CONTACT_UNRESOLVED")]:
        bottom, top = bevel_profiles(ctx, binding, roles=tuple(changed if r is role else r for r in roles))
        assert bottom.status == reason and not bottom.ports and not bottom.turns
        assert top.status == "MEASURED"


def test_a_closed_strip_or_missing_support_never_implies_a_connection():
    ring = make_quad_ring_source(6, 2)
    a = ("e16", "e11", "e5", "e29", "e26", "e21")
    b = ("e12", "e7", "e0", "e27", "e22", "e17")
    for src, sides, reason in [
        (ring, ("RING", a, b, (), ()), "RING"),
        (make_quad_grid_source(1, 1), ("OPEN", ("e0",), ("e2",), ("e3",), ("e1",)), "RAIL_UNRESOLVED"),
    ]:
        ctx = run_pass_1_relations(run_pass_0(src))
        binding = bind_bevels(ctx, strips=(frozenset(src.faces),), rails=(sides,), junctions=(), contacts=())
        profiles = bevel_profiles(ctx, binding)
        assert [p.slot for p in profiles] == ["START", "END"]
        assert all(p.status == reason and not p.ports and not p.turns for p in profiles)


def test_a_collapsed_middle_segment_cannot_turn_positive_fans_into_evidence():
    points = {f"v{i}{j}": (x, 0., j * 2.) for i, x in enumerate((0., 1., 1.1, 1.2, 1.3, 2.3)) for j in (0, 1)}
    points["j"] = 1.15, 0., -1.
    points["v30"] = points["v20"]
    faces = [(f"v{i}0", f"v{i + 1}0", f"v{i + 1}1", f"v{i}1") for i in range(5)]
    faces.append(("v40", "v30", "v20", "v10", "j"))
    seams = (("v10", "v11"), ("v40", "v41"), ("v10", "v20"), ("v20", "v30"), ("v30", "v40"))
    ctx = run_pass_1_relations(run_pass_0(_mesh("collapsed", points, faces, seams)))
    contact = ("e4", "e7", "e10")
    binding = bind_bevels(ctx, strips=(frozenset(("f1", "f2", "f3")),),
                          rails=(("OPEN", ("e1",), ("e11",), contact, ("e6", "e9", "e12")),),
                          junctions=(frozenset(("f5",)),), contacts=((0, 0, contact),))
    assert not ctx.diagnostics.has_blocking
    fans = [f for f in ctx.geometry_facts.local_face_fan_facts.values()
            if f.patch_id == binding.strips[0].patch.id and f.source_vertex_id in ("v20", "v30")]
    assert len(fans) == 2 and all(f.interior_angle_sum > 0 for f in fans)
    bottom, top = bevel_profiles(ctx, binding)
    assert bottom.status == "PROFILE_DEGENERATE" and not bottom.ports and not bottom.turns
    assert top.status == "MEASURED" and top.turns == pytest.approx((0.,) * 4)


def test_collapsed_rail_invalidates_both_profiles():
    profiles = bevel_profiles(*_strip(collapse=("v10", "v11")))
    assert len(profiles) == 2
    assert all(p.status == "RAIL_DEGENERATE" and not p.ports and not p.turns for p in profiles)


def test_a_collapsed_support_segment_only_blocks_the_port_touching_it():
    bottom, top = bevel_profiles(*_strip(collapse=("v00", "v10")))
    assert bottom.status == "PORT_DEGENERATE" and not bottom.ports
    assert top.status == "MEASURED" and top.ports[0].inner_turns is None
    for p in bevel_profiles(*_strip(collapse=("v00", "v01"))):
        assert p.status == "MEASURED" and p.ports[0].inner_turns is None
        assert p.ports[1].inner_turns is not None


@pytest.mark.parametrize("change", [
    {"length": float("inf")}, {"direction": (0., 0., 0.)}, {"direction": (float("nan"), 0., 1.)},
])
def test_only_the_physical_range_on_a_shared_use_is_checked(change):
    source = make_quad_grid_source(1, 1)
    ctx = run_pass_1_relations(run_pass_0(source))
    binding = bind_bevels(ctx, strips=(frozenset(source.faces),), junctions=(), contacts=(),
                          rails=(("OPEN", ("e0",), ("e2",), ("e3",), ("e1",)),))
    geom = ctx.geometry_facts
    chain, = geom.chain_facts.values()
    segments = tuple(replace(s, **change) if s.source_edge_id == "e3" else s for s in chain.segments)
    geom = replace(geom, chain_facts={chain.chain_id: replace(chain, segments=segments)})
    bottom, top = bevel_profiles(replace(ctx, geometry_facts=geom), binding)
    assert bottom.status == "PROFILE_DEGENERATE"
    assert top.status == "RAIL_UNRESOLVED"
