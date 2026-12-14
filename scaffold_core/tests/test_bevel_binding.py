"""
Layer: tests

Rules:
- Bind externally supplied source IDs to real pass-1 fixtures.
- Verify exact patch, side and contact identity without classification.
"""

from dataclasses import replace

import pytest

from scaffold_core.layer_0_source import blender_io
from scaffold_core.layer_0_source.marks import SourceFaceStrength, SourceMark, SourceMarkKind
from scaffold_core.pipeline import bevel_binding
from scaffold_core.pipeline.bevel_binding import BevelBinding, BevelChainKind, bevel_chain_roles, bind_bevels
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.bevel_patches import make_corner_bevel_source
from scaffold_core.tests.fixtures.quad_ladders import make_quad_grid_source, make_quad_ring_source
from scaffold_core.tests.test_blender_io import _fake_context, _with_face_attribute


def _context(source, *cuts):
    marks = source.marks + tuple(SourceMark(SourceMarkKind.USER, e) for e in cuts)
    return run_pass_1_relations(run_pass_0(replace(source, marks=marks)))


def _grid(*extra):
    # The middle two columns form the strip. Junction 0 is on the right.
    return _context(make_quad_grid_source(4, 2), "e1", "e13", "e8", "e18", *extra)


RAILS = ("OPEN", ("e4", "e7"), ("e17", "e19"), ("e1", "e13"), ("e8", "e18"))
REQUEST = dict(
    strips=(frozenset(("f1", "f2", "f5", "f6")),),
    junctions=(frozenset(("f3", "f7")), frozenset(("f0", "f4"))),
    rails=(RAILS,),
    contacts=((0, 1, ("e13", "e1")), (0, 0, ("e8", "e18"))),
)


@pytest.mark.parametrize("swap", (False, True))
@pytest.mark.parametrize("reverse", (False, True))
def test_sides_and_contacts_follow_external_order_without_replacing_pass_facts(swap, reverse):
    ctx = _grid()
    kind, a, b, start, end = RAILS
    if swap:
        a, b, start, end = b, a, start[::-1], end[::-1]
    if reverse:
        a, b, start, end = a[::-1], b[::-1], end, start
    result = bind_bevels(ctx, **{**REQUEST, "rails": ((kind, a, b, start, end),)})
    strip, = result.strips
    assert ctx.feature_snapshot is None
    assert strip.patch is ctx.topology_snapshot.patches[strip.patch.id]
    relation = next(r for r in ctx.relation_snapshot.patch_quad_ladder_relations if r.patch_id == strip.patch.id)
    assert strip.reading is next(r for r in relation.readings if r.columns == (("f1", "f5"), ("f2", "f6")))
    for side, expected in zip((strip.rail_a, strip.rail_b, strip.start, strip.end), (a, b, start, end)):
        assert tuple(s.edge_id for s in side) == expected
        assert all(s.use is ctx.topology_snapshot.patch_chains[s.use.id] for s in side)
    assert all(s.opposite is None and s.neighbor is None for s in strip.rail_a + strip.rail_b)
    assert [(c.strip_index, c.junction_index) for c in result.contacts] == [(0, 1), (0, 0)]
    for contact in result.contacts:
        expected = "START" if contact.junction_index == int(not reverse) else "END"
        assert contact.end == expected
        assert contact.sides is (strip.start if expected == "START" else strip.end)
        for side in contact.sides:
            assert side.neighbor is result.junctions[contact.junction_index]
            assert side.opposite is ctx.topology_snapshot.patch_chains[side.opposite.id]
            assert side.opposite.chain_id == side.use.chain_id
            assert side.opposite.patch_id == side.neighbor.id

    roles = bevel_chain_roles(ctx, result)
    assert roles == bevel_chain_roles(ctx, replace(result, contacts=result.contacts[::-1]))
    assert len(roles) == 8
    assert {r.use.id for r in roles} == set(ctx.topology_snapshot.patch_chains)
    assert all(r.use is ctx.topology_snapshot.patch_chains[r.use.id] for r in roles)
    rails = [r for r in roles if r.role is BevelChainKind.STRIP_SIDE]
    assert [(r.slot, r.edge_ids) for r in rails] == [("RAIL_A", a), ("RAIL_B", b)]
    assert all(r.strip_index == 0 and r.junction_index is None and r.opposite is None for r in rails)
    for contact in result.contacts:
        terminal, mirror = (r for r in roles if r.slot == contact.end)
        assert terminal.role is BevelChainKind.STRIP_END
        assert mirror.role is BevelChainKind.JUNCTION_CONTACT
        assert terminal.edge_ids == mirror.edge_ids == tuple(s.edge_id for s in contact.sides)
        assert terminal.strip_index == mirror.strip_index == 0
        assert terminal.junction_index == mirror.junction_index == contact.junction_index
        assert terminal.use is mirror.opposite and terminal.opposite is mirror.use
    boundary = [r for r in roles if r.role is BevelChainKind.JUNCTION_BOUNDARY]
    assert [r.junction_index for r in boundary] == [0, 1]
    assert all(r.opposite is None and r.strip_index is None and not r.slot for r in boundary)


def test_single_closed_patch_chain_keeps_four_distinct_open_strip_ranges():
    ctx = _context(make_quad_grid_source(1, 1))
    binding = bind_bevels(ctx, strips=(frozenset(("f0",)),), junctions=(), contacts=(),
                          rails=(("OPEN", ("e0",), ("e2",), ("e3",), ("e1",)),))
    roles = bevel_chain_roles(ctx, binding)
    use, = ctx.topology_snapshot.patch_chains.values()
    assert all(r.use is use and r.opposite is None for r in roles)
    assert [(r.slot, r.role.value, r.edge_ids) for r in roles] == [
        ("RAIL_A", "STRIP_SIDE", ("e0",)), ("RAIL_B", "STRIP_SIDE", ("e2",)),
        ("START", "FREE_END", ("e3",)), ("END", "FREE_END", ("e1",)),
    ]
    strip, = binding.strips
    with pytest.raises(ValueError, match="BEVEL_JOIN_PARTIAL_SIDE"):
        bevel_chain_roles(ctx, replace(binding, strips=(replace(strip, start=strip.rail_a),)))


def test_ordinary_neighbours_are_kept_on_free_ends_and_junction_boundaries():
    ctx = _grid()
    strip = bind_bevels(ctx, **{**REQUEST, "junctions": (), "contacts": ()})
    ends = [r for r in bevel_chain_roles(ctx, strip) if r.role is BevelChainKind.FREE_END]
    assert [r.opposite.patch_id for r in ends] == ["patch:seed:f0", "patch:seed:f3"]
    assert all(r.junction_index is None for r in ends)
    nodes = bind_bevels(ctx, strips=(), junctions=REQUEST["junctions"], rails=(), contacts=())
    perimeter = bevel_chain_roles(ctx, nodes)
    assert len(perimeter) == 4
    assert all(r.role is BevelChainKind.JUNCTION_BOUNDARY for r in perimeter)
    assert {r.opposite.id for r in perimeter if r.opposite} == {r.use.id for r in ends}


def test_missing_duplicate_or_misplaced_contact_cannot_become_a_free_end():
    ctx = _grid()
    binding = bind_bevels(ctx, **REQUEST)
    a, b = binding.contacts
    for contacts in ((a,), (a, b, a), (replace(a, junction_index=0), b), (replace(a, sides=b.sides), b)):
        with pytest.raises(ValueError, match="BEVEL_JOIN_CONTACT"):
            bevel_chain_roles(ctx, replace(binding, contacts=contacts))


def test_junction_cannot_claim_a_different_patch_loop():
    ctx = _grid()
    binding = bind_bevels(ctx, **REQUEST)
    a, b = binding.junctions
    with pytest.raises(ValueError, match="BEVEL_BIND_EDGE_USE"):
        bevel_chain_roles(ctx, replace(binding, junctions=(replace(a, loop_ids=b.loop_ids), b)))


def test_terminal_ranges_mirror_exactly_and_leave_the_rest_of_the_junction_visible():
    ctx = _grid()
    binding = bind_bevels(ctx, **REQUEST)
    strip, = binding.strips
    start, end = binding.contacts

    def with_start(sides):
        return replace(binding, strips=(replace(strip, start=sides),), contacts=(replace(start, sides=sides), end))

    a, b = strip.start
    roles = bevel_chain_roles(ctx, with_start((a,)))
    terminal, mirror = (r for r in roles if r.slot == "START")
    rest, = (r for r in roles if r.use is mirror.use and r.role is BevelChainKind.JUNCTION_BOUNDARY)
    assert terminal.edge_ids == mirror.edge_ids == (a.edge_id,)
    assert rest.edge_ids == (b.edge_id,) and rest.opposite is terminal.use

    for change in (dict(opposite=replace(a.opposite)), dict(opposite=strip.end[0].opposite),
                   dict(edge_id=strip.rail_a[0].edge_id)):
        with pytest.raises(ValueError, match="BEVEL_JOIN_PARTIAL_SIDE"):
            bevel_chain_roles(ctx, with_start((replace(a, **change),)))


def test_rails_keep_the_opposing_main_patch_uses_on_an_unmarked_corner():
    ctx = _context(make_corner_bevel_source(rows=3, marked=False))
    strip, = bind_bevels(
        ctx, strips=(frozenset(("f1", "f4", "f7")),), junctions=(), contacts=(),
        rails=(("OPEN", ("e0", "e10", "e17"), ("e4", "e13", "e20"), ("e6",), ("e21",)),),
    ).strips
    for rail, face in ((strip.rail_a, "f0"), (strip.rail_b, "f2")):
        assert all(face in s.neighbor.source_face_ids for s in rail)
        assert all(s.opposite.orientation_sign == -s.use.orientation_sign for s in rail)


def test_empty_request_still_requires_pass_1_but_does_not_walk_the_mesh(monkeypatch):
    ctx = _grid()
    empty = dict(strips=(), junctions=(), rails=(), contacts=())
    monkeypatch.setattr(bevel_binding, "selected_edge_incidence", lambda *_: pytest.fail("walked edges"))
    assert bind_bevels(ctx, **empty) == BevelBinding((), (), ())
    assert bevel_chain_roles(ctx, BevelBinding((), (), ())) == ()
    with pytest.raises(ValueError, match="^BEVEL_BIND_CONTEXT "):
        bind_bevels(replace(ctx, relation_snapshot=None), **empty)
    with pytest.raises(ValueError, match="^BEVEL_BIND_INPUT "):
        bind_bevels(ctx, **{**empty, "rails": (RAILS,)})


def test_ring_permits_a_common_start_and_reversal_but_not_misaligned_columns():
    src = make_quad_ring_source(6, 2)
    ctx = _context(src)
    a = ("e16", "e11", "e5", "e29", "e26", "e21")
    b = ("e12", "e7", "e0", "e27", "e22", "e17")
    kwargs = dict(strips=(frozenset(src.faces),), junctions=(), contacts=())
    binding = bind_bevels(ctx, **kwargs, rails=(("RING", a, b, (), ()),))
    strip, = binding.strips
    assert strip.reading.is_closed and not strip.start and not strip.end
    assert tuple(s.edge_id for s in strip.rail_b) == b
    roles = bevel_chain_roles(ctx, binding)
    assert all(r.role is BevelChainKind.STRIP_SIDE for r in roles)
    assert [(r.slot, r.edge_ids) for r in roles] == [("RAIL_A", a), ("RAIL_B", b)]
    with pytest.raises(ValueError, match="^BEVEL_BIND_LADDER_MISMATCH"):
        bind_bevels(ctx, **kwargs, rails=(("RING", a, b[1:] + b[:1], (), ()),))


@pytest.mark.parametrize("change,reason", [
    (dict(strips=(frozenset(("f1",)),)), "PATCH_PARTIAL"),
    (dict(strips=(frozenset(("f999",)),)), "FACE_SCOPE"),
    (dict(junctions=REQUEST["strips"]), "OVERLAP"),
    (dict(rails=()), "INPUT"),
    (dict(rails=(("OPEN", RAILS[1], RAILS[2][::-1], *RAILS[3:]),)), "LADDER_MISMATCH"),
    (dict(rails=(("OPEN", RAILS[1], RAILS[2], RAILS[4], RAILS[3]),)), "LADDER_MISMATCH"),
    (dict(rails=(("OPEN", RAILS[1], RAILS[1], *RAILS[3:]),)), "RAILS"),
    (dict(rails=(("OPEN", *RAILS[3:], *RAILS[1:3]),)), "RAIL_NEIGHBOR"),
    (dict(contacts=REQUEST["contacts"][:1]), "CONTACT_MISSING"),
    (dict(contacts=(REQUEST["contacts"][0],) * 2), "CONTACT_EDGES"),
    (dict(contacts=((0, 1, ("e8", "e18")), (0, 0, ("e1", "e13")))), "CONTACT_EDGES"),
    (dict(contacts=((0, 1, ("e1",)),)), "CONTACT_EDGES"),
    (dict(contacts=((0, 1, ("e1", "e13", "e13")),)), "CONTACT_EDGES"),
    (dict(contacts=((0, -1, ("e1", "e13")),)), "CONTACT_EDGES"),
    (dict(contacts=((False, 1, ("e1", "e13")),)), "CONTACT_INPUT"),
])
def test_incomplete_or_contradictory_requests_are_refused(change, reason):
    with pytest.raises(ValueError, match=f"^BEVEL_BIND_{reason} "):
        bind_bevels(_grid(), **{**REQUEST, **change})


def test_user_cut_through_the_strip_is_not_ignored():
    with pytest.raises(ValueError, match="^BEVEL_BIND_PATCH_SPLIT"):
        bind_bevels(_grid("e5", "e16"), **REQUEST)


def test_a_complete_contact_must_still_span_one_whole_end():
    ctx = _grid("e2")
    with pytest.raises(ValueError, match="^BEVEL_BIND_CONTACT_END"):
        bind_bevels(ctx, strips=REQUEST["strips"], junctions=(frozenset(("f0",)),),
                    rails=(RAILS,), contacts=((0, 0, ("e1",)),))


def test_one_junction_at_both_ends_keeps_both_terminals_in_one_contact():
    source = make_quad_ring_source(6, 2)
    boundaries = ("e1", "e3", "e4", "e6")
    ctx = _context(source, *boundaries)
    rails = ("OPEN", ("e7", "e12", "e17", "e22", "e27"), ("e11", "e16", "e21", "e26", "e29"),
             ("e1", "e4"), ("e3", "e6"))
    junction = frozenset(("f0", "f1"))
    params = dict(strips=(frozenset(source.faces) - junction,), junctions=(junction,), rails=(rails,))
    result = bind_bevels(ctx, **params, contacts=((0, 0, boundaries),))
    contact, = result.contacts
    strip, = result.strips
    assert (contact.strip_index, contact.junction_index, contact.end) == (0, 0, "BOTH")
    assert tuple(side.edge_id for side in contact.sides) == ("e1", "e4", "e3", "e6")
    assert all(a is b for a, b in zip(contact.sides, strip.start + strip.end))
    assert all(side.neighbor is result.junctions[0] for side in contact.sides)
    roles = bevel_chain_roles(ctx, result)
    for role in (BevelChainKind.STRIP_END, BevelChainKind.JUNCTION_CONTACT):
        assert [(r.slot, r.edge_ids) for r in roles if r.role is role] == [
            ("START", ("e1", "e4")), ("END", ("e3", "e6")),
        ]
    with pytest.raises(ValueError, match="^BEVEL_BIND_CONTACT_EDGES"):
        bind_bevels(ctx, **params, contacts=((0, 0, rails[-1]),))


def test_one_connected_role_cannot_be_split_across_an_internal_seam():
    ctx = _context(make_quad_grid_source(2, 1), "e1")
    groups = (frozenset(("f0",)), frozenset(("f1",)))
    with pytest.raises(ValueError, match="^BEVEL_BIND_GROUP_SPLIT edge=e1"):
        bind_bevels(ctx, strips=(), junctions=groups, rails=(), contacts=())
    rails = (("OPEN", ("e0",), ("e2",), ("e3",), ("e1",)),
             ("OPEN", ("e4",), ("e6",), ("e1",), ("e5",)))
    with pytest.raises(ValueError, match="^BEVEL_BIND_GROUP_SPLIT edge=e1"):
        bind_bevels(ctx, strips=groups, junctions=(), rails=rails, contacts=())


def test_duplicate_matching_ladder_is_not_resolved_by_first_match():
    ctx = _grid()
    rel = ctx.relation_snapshot
    ambiguous = replace(rel, patch_quad_ladder_relations=rel.patch_quad_ladder_relations * 2)
    with pytest.raises(ValueError, match="^BEVEL_BIND_LADDER_AMBIGUOUS"):
        bind_bevels(replace(ctx, relation_snapshot=ambiguous), **REQUEST)


def test_missing_opposite_use_is_not_a_mesh_boundary():
    ctx = _grid()
    topo = ctx.topology_snapshot
    uses = {k: v for k, v in topo.patch_chains.items() if "f0" not in topo.patches[v.patch_id].source_face_ids}
    with pytest.raises(ValueError, match="^BEVEL_BIND_EDGE_USE"):
        bind_bevels(replace(ctx, topology_snapshot=replace(topo, patch_chains=uses)), **REQUEST)


def test_suppressing_face_strength_skips_attribute_access_and_keeps_all_other_source_facts(monkeypatch):
    ctx = _with_face_attribute(_fake_context(), 16384)
    default = blender_io.read_source_mesh_from_blender(ctx)
    assert default.faces["f0"].face_strength == SourceFaceStrength.STRONG
    assert default == blender_io.read_source_mesh_from_blender(ctx, include_face_strength=True)
    with monkeypatch.context() as patch:
        patch.setattr(blender_io, "_face_strength_values", lambda mesh: pytest.fail("attribute read"))
        raw = blender_io.read_source_mesh_from_blender(ctx, include_face_strength=False)
    assert raw == replace(default, faces={"f0": replace(default.faces["f0"], face_strength=None)})
    assert blender_io.read_source_mesh_from_blender(ctx) == default
