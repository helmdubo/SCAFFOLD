"""
Layer: tests

Rules:
- Check complete, occurrence-specific evidence on existing pass-1 fixtures.
- No solve, seam policy or automatic promotion of ambiguous contacts.
"""

import json
from dataclasses import FrozenInstanceError, asdict, replace

import pytest

from scaffold_core.pipeline.bevel_binding import bind_bevels
from scaffold_core.pipeline.chain_relations import chain_relations, enclosed_loops
from scaffold_core.pipeline.inspection import inspect_chain_structure
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests import test_belt_openings
from scaffold_core.tests.fixtures.non_manifold import make_three_quad_non_manifold_source
from scaffold_core.tests.test_bevel_binding import REQUEST, _grid
from scaffold_core.tests.test_loop_sides import _window
from scaffold_core.tests.test_scaffold_graph import make_segmented_cylinder_tube_without_caps_with_one_seam_source
from scaffold_core.tests.test_surface_paths import _wall


def test_all_occurrences_keep_loop_order_spines_local_ribs_and_unassigned_reasons():
    context = _wall()
    structure = inspect_chain_structure(context)
    rows = chain_relations(context, structure)
    assert rows.keys() == context.topology_snapshot.patch_chains.keys()
    assert json.loads(json.dumps({k: asdict(r) for k, r in rows.items()}, allow_nan=False)).keys() == rows.keys()
    assert [r.reason for r in rows.values() if r.spine is None] == ["NOT_ONE_SURFACE_LINE"] * 2
    for uid, row in rows.items():
        assert rows[row.previous].next == rows[row.next].previous == uid
        assert (row.reason is None) == (row.spine is not None)
        if row.twin is not None:
            assert rows[row.twin].twin == uid and row.twin_status == "TWIN"
        else:
            assert row.twin_status == "BOUNDARY"
    for i, spine in enumerate(structure.spines):
        assert all(rows[u.id].spine == i for u in spine.uses)
        assert {r.id for r in spine.ribs} == {uid for uid, row in rows.items() if i in row.rib_of}
        assert {r.id for r in spine.ribs} == {r for u in spine.uses for r in rows[u.id].ribs}
        for a, b in zip(spine.uses, spine.uses[1:]):
            assert rows[a.id].continues == (b.id,) and rows[b.id].previous != a.id
    with pytest.raises(FrozenInstanceError):
        row.spine = 42


def test_opposite_does_not_imply_parallel_and_common_plane_does_not_imply_continuation():
    context = _window(taper=.05)
    graph = inspect_chain_structure(context)
    rows = chain_relations(context, graph)
    wall, opening = (s for s in graph.loops if s.opposites)
    assert sum(bool(rows[u.id].parallel) for u in wall.uses) == 2
    assert enclosed_loops(context) == {wall.loop.id: (opening.loop.id,)}
    assert all(rows[u.id].opening_loops == (opening.loop.id,) for u in wall.uses)
    for sides in (wall, opening):
        for a, b in sides.opposites:
            assert rows[a.id].opposite == b.id and rows[b.id].opposite == a.id
    for u in opening.uses:
        row = rows[u.id]
        assert row.parallel == (row.opposite,)
        assert {row.previous, row.next} <= set(row.common_support) & set(row.orthogonal)
        assert not row.continues and not row.through_opening
        assert row.outer_loops == (wall.loop.id,)


def test_seam_self_is_a_twin_and_opposite_surface_arcs_are_not_parallel_3d_lines():
    context = run_pass_1_relations(run_pass_0(make_segmented_cylinder_tube_without_caps_with_one_seam_source()))
    structure = inspect_chain_structure(context)
    rows = chain_relations(context, structure)
    a, b = (uid for uid, r in rows.items() if r.twin)
    assert rows[a].twin == b and rows[b].twin == a
    arc, other = (uid for uid, r in rows.items() if not r.twin)
    assert rows[arc].opposite == other and not rows[arc].parallel and not rows[other].parallel


def test_ambiguous_incidence_lists_every_candidate_and_selects_none():
    context = run_pass_1_relations(run_pass_0(make_three_quad_non_manifold_source()))
    rows = chain_relations(context, inspect_chain_structure(context))
    shared = {uid for uid, r in rows.items() if r.twin_status == "AMBIGUOUS"}
    assert len(shared) == 3
    for uid in shared:
        assert rows[uid].twin is None and set(rows[uid].twin_candidates) == shared - {uid}


def test_identical_winding_on_the_two_sides_does_not_make_a_twin():
    source = _wall().source_snapshot
    face = source.faces["f1"]
    reverse = replace(face, vertex_ids=face.vertex_ids[:1] + face.vertex_ids[:0:-1], edge_ids=face.edge_ids[::-1])
    changed = replace(source, faces={**source.faces, face.id: reverse})
    context = run_pass_1_relations(run_pass_0(changed))
    rows = chain_relations(context, inspect_chain_structure(context))
    same = [r for r in rows.values() if r.twin_status == "SAME_ORIENTATION"]
    assert len(same) == 4 and all(r.twin is None and len(r.twin_candidates) == 1 for r in same)


def test_ambiguous_crossings_remain_visible_without_continuation():
    context = _wall()
    rel = context.relation_snapshot
    ambiguous = replace(rel, connected_direction_families=rel.connected_direction_families * 2)
    context = replace(context, relation_snapshot=ambiguous)
    graph = inspect_chain_structure(context)
    rows = chain_relations(context, graph)
    assert not any(r.continues for r in rows.values())
    assert sum(bool(r.ambiguous) for r in rows.values()) == 6
    for link in graph.links:
        if link.status == "AMBIGUOUS":
            assert link.after.id in rows[link.before.id].ambiguous


def test_bevel_only_relates_whole_rails():
    context = _grid()
    binding = bind_bevels(context, **REQUEST)
    graph = inspect_chain_structure(context, binding)
    strip, = binding.strips
    a, b = strip.rail_a[0].use.id, strip.rail_b[0].use.id
    rows = chain_relations(context, graph, binding)
    assert rows[a].across_bevel == (b,) and rows[b].across_bevel == (a,)
    partial = replace(binding, strips=(replace(strip, rail_a=strip.rail_a[:-1]),))
    assert not any(r.across_bevel for r in chain_relations(context, graph, partial).values())


@pytest.mark.parametrize("offset", (0., 9.))
def test_confirmed_enclosure_links_the_actual_outer_loop_and_opposite_reveal_sides(offset):
    context, binding = test_belt_openings._window(offset=offset, with_binding=True)
    graph = inspect_chain_structure(context, binding)
    rows = chain_relations(context, graph, binding)
    for strip in binding.strips:
        a, b = strip.rail_a[0].opposite, strip.rail_b[0].opposite
        assert rows[a.id].across_bevel == (b.id,) and rows[b.id].across_bevel == (a.id,)
    if offset:
        assert not any(r.opening_loops or r.outer_loops or r.through_opening for r in rows.values())
        return
    opening, = (o for o in graph.openings if o.status == "THROUGH_OPENING")
    top = context.topology_snapshot
    for a, b in opening.sides:
        for x, y in ((a, b), (b, a)):
            assert rows[x.id].through_opening == (y.id,)
            assert top.loops[x.loop_id].kind.value == "OUTER"
            outer, = rows[x.id].outer_loops
            assert outer != x.loop_id and top.loops[outer].patch_id == x.patch_id
            assert all(rows[k].opening_loops == (x.loop_id,) for k in top.loops[outer].patch_chain_ids)
