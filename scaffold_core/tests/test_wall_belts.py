"""
Layer: tests

Rules:
- Two shells with a common sill test both G3 ring evidence and actual G5 stitches.
- Exercise rejection without depending on a field capture.
"""

from dataclasses import replace
from unittest.mock import patch

import pytest

from scaffold_core.layer_3_relations.model import DihedralKind
from scaffold_core.layer_5_runtime.islands import build_islands
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features, run_pass_3_filters
from scaffold_core.pipeline.wall_belts import plan_wall_belts, wall_belt_islands
from scaffold_core.tests.fixtures.quad_ladders import _mesh
from scaffold_core.user_filters.model import FilterOptions, SeamDirectiveKind


def _walls(*, offsets=(.01, .02, .03, .04), bridge=True, recess=True, reverse=False, reveal=False):
    points, faces, seams = {}, [], []
    for side, size in (("a", 4.), ("b", 3.)):
        for i, (x, y) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
            for j in range(3):
                r = size + (offsets[i] if side == "a" and j == 1 else 0.)
                points[f"{side}{i}{j}"] = (r * x, r * y, 2. * j)
                if j:
                    seams.append((f"{side}{i}{j-1}", f"{side}{i}{j}"))
        for i in range(4):
            a, b = side + str(i), side + str((i + 1) % 4)
            rows = [(a+"0", b+"0", b+"1", a+"1"), (a+"1", b+"1", b+"2", a+"2")]
            if i == 0 or (recess and i == 2 and side == "a"):
                boundary = (a+"0", b+"0", b+"1", b+"2", a+"2", a+"1")
                rim = [side + ("w" if i == 0 else "x") + str(j) for j in range(6)]
                for k, (x, z) in zip(rim, ((-1, 1), (1, 1), (1, 2), (1, 3), (-1, 3), (-1, 2))):
                    points[k] = (x, -size, z) if i == 0 else (-x, size + .5, z)
                rows = [(boundary[j-1], boundary[j], rim[j], rim[j-1]) for j in range(6)]
            faces.extend(f if side == "a" else f[::-1] for f in rows)
    if bridge:
        faces.append(("aw0", "aw1", "bw1", "bw0"))
        seams.append(("bw0", "bw1"))
    if reveal:
        faces.append(("aw1", "aw2", "bw2", "bw1"))
        seams.extend((("aw1", "aw2"), ("bw1", "bw2"), ("aw1", "bw1")))
    if reverse:
        faces.reverse()
    source = _mesh("rings", points, faces, seams)
    features = run_pass_2_features(run_pass_1_relations(run_pass_0(source)))
    return run_pass_3_filters(features, FilterOptions((0., 0., 1.)))


@pytest.mark.parametrize("reverse", [False, True])
def test_separate_the_damaged_ring_only(reverse):
    c = _walls(reverse=reverse)
    trial, belts = plan_wall_belts(c)
    belt, = belts
    assert c.topology_snapshot is trial.topology_snapshot
    assert not c.filter_snapshot.directives
    assert len(belt.members) == len(belt.rails) == 4
    assert c.geometry_facts.chain_facts[belt.cut].source_vertex_run[1] == "a31"
    assert len(belt.contacts) == 1
    assert {d.chain_id for d in trial.filter_snapshot.directives} == belt.rails | belt.contacts
    assert {d.chain_id for d in trial.filter_snapshot.directives
            if d.kind is SeamDirectiveKind.JOIN} == belt.rails - {belt.cut}
    result = build_islands(trial)
    assert len(result.islands) == 2
    accepted = {d.chain_id for d in result.decisions if d.accepted}
    assert accepted & belt.rails == belt.rails - {belt.cut}
    assert not accepted & belt.contacts
    assert len(belt.inner_rails - accepted) == 1
    island, = wall_belt_islands(belts, result)
    assert set(result.island_by_patch_id[p] for p in belt.members) == {island}
    assert wall_belt_islands((), result) == frozenset()


@pytest.mark.parametrize("options", [{"bridge": False}, {"offsets": (0.,) * 4}])
def test_no_opening_or_an_intact_ring_needs_no_inspection(options):
    c = _walls(**options)
    with patch("scaffold_core.pipeline.wall_belts.inspect_chain_structure", side_effect=AssertionError):
        assert plan_wall_belts(c) == (c, ())


def test_no_arbitrary_cut_when_defects_tie():
    c = _walls(offsets=(.01,) * 4)
    assert plan_wall_belts(c) == (c, ())


def test_losing_one_endpoint_crossing_or_protecting_a_contact_abstains():
    c = _walls()
    trial, (belt,) = plan_wall_belts(c)
    old = c.relation_snapshot
    crossing = next(x for f in old.connected_direction_families for x in f.crossing_records
                    if x.kind == "SCAFFOLD_NODE" and x.shared_chain_id == belt.cut)
    families = tuple(replace(f, crossing_records=tuple(x for x in f.crossing_records if x is not crossing))
                     for f in old.connected_direction_families)
    missing = replace(c, relation_snapshot=replace(old, connected_direction_families=families))
    assert plan_wall_belts(missing) == (missing, ())
    d = next(d for d in trial.filter_snapshot.directives if d.chain_id in belt.contacts)
    protected = replace(d, kind=SeamDirectiveKind.JOIN, rule="explicit attachment")
    directed = replace(c, filter_snapshot=replace(c.filter_snapshot, directives=(protected,)))
    assert plan_wall_belts(directed) == (directed, ())


def test_mixed_clean_and_noisy_rails_retain_the_clean_stitch():
    c = _walls(offsets=(.002, .004, 0., .006))
    plan, belts = plan_wall_belts(c)
    belt, = belts
    clean, = (k for k in belt.rails if c.geometry_facts.chain_facts[k].source_vertex_run[1] == "a21")
    assert clean not in belt.contacts
    result = build_islands(plan)
    assert wall_belt_islands(belts, result)
    assert any(d.accepted and d.chain_id == clean for d in result.decisions)


def test_a_broken_ring_cannot_turn_a_curved_use_into_a_straight_support():
    from scaffold_core.layer_3_relations.model import PatchChainShapeKind
    c = _walls()
    _, (belt,) = plan_wall_belts(c)
    rel = c.relation_snapshot
    shapes = list(rel.patch_chain_shape_relations)
    i = next(i for i, s in enumerate(shapes) if s.chain_id in belt.rails and s.chain_id != belt.cut)
    shapes[i] = replace(shapes[i], kind=PatchChainShapeKind.SURFACE_CURVE)
    c = replace(c, relation_snapshot=replace(rel, patch_chain_shape_relations=tuple(shapes)))
    assert plan_wall_belts(c) == (c, ())


def test_an_actual_rigid_overlap_refusal_prevents_acceptance():
    c = _walls(recess=False)
    trial, belts = plan_wall_belts(c)
    solved = build_islands(trial)
    assert any(d.reason == "would overlap the island" for d in solved.decisions)
    with pytest.raises(ValueError, match="WALL_BELT_MEMBERSHIP"):
        wall_belt_islands(belts, solved)


def test_inconsistent_assembly_or_a_broken_partner_rejects_the_trial():
    trial, belts = plan_wall_belts(_walls())
    belt, = belts
    assembly = build_islands(trial)
    contact = next(iter(belt.contacts))
    changed = tuple(replace(d, accepted=True) if d.chain_id == contact else d for d in assembly.decisions)
    with pytest.raises(ValueError, match="WALL_BELT_STITCH_DELTA"):
        wall_belt_islands(belts, replace(assembly, decisions=changed))
    changed = tuple(replace(d, accepted=False) if d.chain_id in belt.inner_rails else d for d in assembly.decisions)
    with pytest.raises(ValueError, match="WALL_BELT_PARTNER"):
        wall_belt_islands(belts, replace(assembly, decisions=changed))


def test_recognition_uses_g2_internal_stations_before_assembly():
    context = _walls()
    with patch("scaffold_core.layer_5_runtime.islands.build_islands", side_effect=AssertionError), \
            patch("scaffold_core.layer_5_runtime.pins.run_skeleton_solve", side_effect=AssertionError):
        _, (band,) = plan_wall_belts(context)
    geometry = context.geometry_facts
    vertices = dict(geometry.vertex_facts)
    key, = (vid for vid, v in context.topology_snapshot.vertices.items() if "a31" in v.source_vertex_ids)
    vertices[key] = replace(vertices[key], angle_defect=0.)
    revised = replace(context, geometry_facts=replace(geometry, vertex_facts=vertices))
    _, (other,) = plan_wall_belts(revised)
    assert band.cut != other.cut
    assert geometry.chain_facts[other.cut].source_vertex_run[1] == "a21"


def test_two_convex_cycles_do_not_prove_an_inner_and_outer_wall():
    c = _walls()
    rel = c.relation_snapshot
    seams = {k: replace(a, dihedral_kind=DihedralKind.CONVEX) for k, a in rel.patch_adjacencies.items()}
    revised = replace(c, relation_snapshot=replace(rel, patch_adjacencies=seams))
    assert plan_wall_belts(revised) == (revised, ())


def test_an_explicit_cut_of_the_only_opening_prevents_a_proposal():
    c = _walls()
    plan, (belt,) = plan_wall_belts(c)
    cut, = (d for d in plan.filter_snapshot.directives if d.chain_id in belt.contacts)
    explicit = replace(c, filter_snapshot=replace(c.filter_snapshot, directives=(cut,)))
    assert plan_wall_belts(explicit) == (explicit, ())


def test_a_reveal_between_apertures_stays_off_both_wall_paths():
    c = _walls(reveal=True)
    trial, belts = plan_wall_belts(c)
    belt, = belts
    assembly = build_islands(trial)
    assert wall_belt_islands(belts, assembly)
    reveal = set(c.topology_snapshot.patches) - belt.members - belt.inner_members
    assert len(reveal) == 1
    assert any(set(q.patch_ids) == reveal for q in assembly.islands)
    assert any(set(q.patch_ids) == belt.inner_members for q in assembly.islands)


def test_reveal_already_ineligible_for_stitching_is_not_reclassified_as_a_belt_cut():
    from scaffold_core.pipeline import wall_belts
    c = _walls(reveal=True)
    plan, (belt,) = plan_wall_belts(c)
    contact, = (d.chain_id for d in plan.filter_snapshot.directives
                if d.chain_id in belt.contacts and belt.inner_members.intersection((d.first_patch_id, d.second_patch_id))
                and not belt.members.intersection((d.first_patch_id, d.second_patch_id)))
    defects = wall_belts._defects(c, c.topology_snapshot.chains)
    defects[contact] = 2 * wall_belts.STITCH_DEFECT_TOLERANCE
    with patch.object(wall_belts, "_defects", return_value=defects):
        amended, (other,) = plan_wall_belts(c)
    assert other.contacts == belt.contacts - {contact}
    assert all(d.chain_id != contact for d in amended.filter_snapshot.directives)
