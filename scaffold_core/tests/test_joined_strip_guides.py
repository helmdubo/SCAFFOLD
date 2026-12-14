"""
Layer: tests

Rules:
- Derive marks from real pass-3 directives and actual stitches on a synthetic arc.
- Leave the owner's neighbours, the G5 layout and diagnostics unchanged.
"""

from dataclasses import replace

import pytest

from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
from scaffold_core.pipeline.bevel_binding import bind_bevels
from scaffold_core.pipeline.bevel_joins import joined_strip_guides, plan_bevel_joins
from scaffold_core.pipeline.passes import run_pass_2_features, run_pass_3_filters
from scaffold_core.tests.fixtures.strip_patches import _mesh, make_flat_strip_with_flaps_source
from scaffold_core.tests.test_bevel_binding import _context
from scaffold_core.tests.test_layer_4_features import ON, _quarter_annulus
from scaffold_core.user_filters.model import FilterOptions


def _arc(ngon=False, junction=False):
    """A sector with four slanted bevel leaves, then a wall across each bevel."""
    src = make_flat_strip_with_flaps_source(_quarter_annulus, 4, 1)
    points = {v.id: v.position for v in src.vertices.values()}
    faces = {f.id: f.vertex_ids for f in src.faces.values()}
    seams = [src.edges[m.target_id].vertex_ids for m in src.marks]
    groups, rails = [], []

    def edge(a, b):
        return f"e_{min(a, b)}_{max(a, b)}"

    def chain(vertices):
        return tuple(edge(a, b) for a, b in zip(vertices, vertices[1:]))

    for side, count in (("a", 4), ("b", 1), ("c", 4), ("d", 1)):
        outer = [f"{side}{i}" for i in range(count + 1)]
        for key in outer:
            x, y, z = points[key]
            points[key] = (x + .05, y + .0375, z)
            points[key + "w"] = (x + .05, y + .0375, z - 1)
        for a, b in zip(outer, outer[1:]):
            faces["wall_" + a] = (b, a, a + "w", b + "w")
            seams.append((a, b))
        group = [f"flap_{side}{i}" for i in range(count)]
        inner = [faces[f][1] for f in group] + [faces[group[-1]][0]]
        groups.append(frozenset(group))
        rails.append(("OPEN", chain(inner), chain(outer),
                      (edge(inner[0], outer[0]),), (edge(inner[-1], outer[-1]),)))
    if ngon:
        for i in range(4):
            faces.pop(f"f{i}_0")
        faces["f0_0"] = tuple(f"c{i}_0" for i in range(5)) + tuple(f"c{i}_1" for i in reversed(range(5)))
    nodes, contacts = (), ()
    if junction:
        x, y, z = points["b0"]
        points["b0"] = (x + .02, y, z)
        faces["node"] = ("c4_0", "a4", "b0")
        seams.extend((("c4_0", "a4"), ("c4_0", "b0")))
        nodes = (frozenset(("node",)),)
        contacts = ((0, 0, rails[0][4]), (1, 0, rails[1][3]))
    ctx = _context(_mesh("arc", points, faces, seams))
    binding = bind_bevels(ctx, strips=tuple(groups), rails=tuple(rails), junctions=nodes, contacts=contacts)
    plan = plan_bevel_joins(run_pass_3_filters(run_pass_2_features(ctx, ON), FilterOptions((0, 0, 1))), binding)
    return plan, binding, run_skeleton_solve(plan)


@pytest.fixture(scope="module")
def arc():
    return _arc()


def test_guides_walk_the_owner_loop_without_changing_the_shared_skeleton(arc):
    plan, binding, result = arc
    assert len(plan.feature_snapshot.constraints) == 3  # two are bevel leaves
    guides, notes = joined_strip_guides(plan, binding, result)
    assert not notes and set(guides) == {"island:0"}
    assert guides["island:0"] == (
        tuple((f"f{i}_0", f"e_c{i}_0_c{i+1}_0") for i in range(4)),
        (("f3_0", "e_c4_0_c4_1"),),
        tuple((f"f{i}_0", f"e_c{i}_1_c{i+1}_1") for i in reversed(range(4))),
        (("f0_0", "e_c0_0_c0_1"),),
    )
    swapped = replace(binding, strips=binding.strips[::-1])
    assert joined_strip_guides(plan, swapped, result) == (guides, notes)
    assert result == run_skeleton_solve(plan)
    assert any("strip constraint not applied" in m for m in result.skeletons[0].diagnostics)
    assert result.skeletons[0].frame == "FRAME_FREE"


def test_ngon_with_several_sites_on_one_rail_requires_its_tessellation():
    assert joined_strip_guides(*_arc(ngon=True)) == ({}, ("STRIP_GUIDE_FACE_COLLAPSE_RISK island:0",))


def test_guides_can_carry_one_bound_junction_leaf_without_marking_it(arc):
    plan, binding, result = _arc(junction=True)
    owner = result.assembly.island_by_patch_id[result.patch_by_source_face["f0_0"]]
    assert result.assembly.island_by_patch_id[result.patch_by_source_face["node"]] == owner
    guides, notes = joined_strip_guides(plan, binding, result)
    assert not notes and guides[owner] == next(iter(joined_strip_guides(*arc)[0].values()))
    for contacts in ((), binding.contacts * 2):
        invalid = replace(binding, contacts=contacts)
        assert joined_strip_guides(plan, invalid, result) == ({}, (f"STRIP_GUIDE_JUNCTION {owner}",))


def test_skip_when_pins_rigid_frame_or_conflict_already_claim_the_chart(arc):
    plan, binding, result = arc
    first, *rest = result.skeletons
    pinned = replace(result, vertices=(replace(result.vertices[0], island_id=first.island_id),))
    rigid = replace(result, skeletons=(replace(first, frame="UNFOLDED"), *rest))
    for fixed in (pinned, rigid):
        assert joined_strip_guides(plan, binding, fixed) == ({}, ("STRIP_GUIDE_FIXED island:0",))
    conflicting = replace(result, skeletons=(replace(first, rail_frame_conflicts=("conflict",)), *rest))
    assert joined_strip_guides(plan, binding, conflicting) == ({}, ("STRIP_GUIDE_CONFLICT island:0",))


def test_directives_alone_are_insufficient_and_partial_bindings_are_refused(arc):
    plan, binding, result = arc
    unsewn = replace(result, stitched_chain_ids=frozenset())
    assert joined_strip_guides(plan, binding, unsewn) == ({}, ("STRIP_GUIDE_NOT_JOINED island:0",))
    first, *rest = binding.strips
    partial = replace(binding, strips=(replace(first, rail_a=first.rail_a[:-1]), *rest))
    assert joined_strip_guides(plan, partial, result) == ({}, ("STRIP_GUIDE_ATTACHMENT island:0",))
    missing_owner = replace(binding, strips=tuple(rest))
    assert joined_strip_guides(plan, missing_owner, result) == ({}, ("STRIP_GUIDE_MULTIPLE_OWNERS island:0",))


def test_no_guides_on_free_profiles_or_without_side_faces(arc):
    plan, binding, result = arc
    feature = plan.feature_snapshot
    owner = next(c for c in feature.constraints if c.patch_id == "patch:seed:f0_0")
    free = replace(owner, free_end_patch_chain_ids=(owner.patch_chain_ids[1],))
    changed = replace(plan, feature_snapshot=replace(feature, constraints=(free,)))
    assert joined_strip_guides(changed, binding, result) == ({}, ("STRIP_GUIDE_UNSUPPORTED_PROFILE island:0",))
    facts = plan.geometry_facts
    sides = dict(facts.patch_chain_facts)
    key = owner.patch_chain_ids[0]
    sides[key] = replace(sides[key], segment_side_face_ids=())
    changed = replace(plan, geometry_facts=replace(facts, patch_chain_facts=sides))
    assert joined_strip_guides(changed, binding, result) == ({}, ("STRIP_GUIDE_SIDE island:0",))
