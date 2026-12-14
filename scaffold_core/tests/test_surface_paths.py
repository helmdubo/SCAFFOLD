"""
Layer: tests

Rules:
- Compare turns on the actual patch with turns through a folded seam.
- Check provenance, ambiguity, closed paths and separate seam occurrences.
- Run on the real pipeline with and without optional bevel binding.
"""

import json
from dataclasses import replace
from math import cos, pi, sin

import pytest

from scaffold_core.pipeline.inspection import inspect_chain_structure, inspect_pipeline_context
from scaffold_core.pipeline.surface_paths import complete_belt_spines, opposite_spines, spine_sections
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features, run_pass_3_filters
from scaffold_core.tests import test_belt_openings
from scaffold_core.tests.fixtures.closed_shared_loop import make_closed_shared_boundary_loop_source
from scaffold_core.tests.fixtures.strip_patches import _mesh
from scaffold_core.tests.test_bevel_belt_loops import _cube
from scaffold_core.tests.test_loop_sides import _window
from scaffold_core.tests.test_scaffold_graph import make_segmented_cylinder_tube_without_caps_with_one_seam_source


def _wall(angle=pi / 2, tilt=0., reverse=False):
    # Four cross sections. The outer two flaps keep the end ribs separate
    # from both rails. The middle face changes direction in 3D only.
    x, y = cos(angle), sin(angle)
    points = [(0., 0.), (1., 0.), (1. + x, y), (2. + x, y)]
    vertices = {f"v{i}{j}": (a, b, j * (2. + tilt * i)) for i, (a, b) in enumerate(points) for j in (0, 1)}
    faces = {f"f{i}": (f"v{i}0", f"v{i+1}0", f"v{i+1}1", f"v{i}1") for i in range(3)}
    vertices.update(left=(-1., 0., 1.), right=(3. + x, y, 1.))
    faces.update(left=("v00", "v01", "left"), right=("v31", "v30", "right"))
    if reverse:
        faces = {key: value[::-1] for key, value in reversed(tuple(faces.items()))}
    marks = [(f"v{i}0", f"v{i}1") for i in range(4)]
    return run_pass_1_relations(run_pass_0(_mesh("folded", vertices, faces, marks)))


@pytest.mark.parametrize("angle", (0., pi / 8, pi / 2, 2 * pi / 3))
@pytest.mark.parametrize("reverse", (False, True))
def test_folding_without_intrinsic_turn_keeps_the_two_spines_and_their_own_ribs(angle, reverse):
    ctx = _wall(angle, reverse=reverse)
    graph = inspect_chain_structure(ctx)
    top = ctx.topology_snapshot
    spines = [s for s in graph.spines if s.status == "OPEN"]
    assert len(spines) == 2
    assert {tuple(top.patches[u.patch_id].source_face_ids[0] for u in s.uses) for s in spines} == {
        ("f0", "f1", "f2"), ("f2", "f1", "f0"),
    }
    for s in spines:
        assert s.straighten_candidate and s.plane.status == ("PLANAR" if angle else "COLLINEAR")
        assert len(s.ribs) == 6 and len({u.chain_id for u in s.ribs}) == 4
        for u in (*s.uses, *s.ribs):
            assert u is top.patch_chains[u.id]
        for a, b in zip(s.uses, s.uses[1:]):
            link, = (l for l in graph.links if l.before is a and l.after is b)
            assert link.status == "CONTINUES" and link.angle == pytest.approx(pi)
            assert link.crossing.kind == "SCAFFOLD_NODE"
            assert link.crossing.shared_chain_id == link.hinge
            assert link.hinge in {u.chain_id for u in s.ribs}
    assert {u.id for u in spines[0].ribs} == {u.id for u in spines[1].ribs}
    assert (spines[0], spines[1]) in graph.opposite_spines
    a, b = spines
    assert tuple(s.first for s in graph.spine_sections) == a.uses
    assert tuple(s.second for s in graph.spine_sections) == b.uses[::-1]
    for s in graph.spine_sections:
        uses = top.loops[s.first.loop_id].patch_chain_ids
        i = s.first.position_in_loop
        assert s.start is top.patch_chains[uses[i - 1]]
        assert s.end is top.patch_chains[uses[(i + 1) % 4]]
    for other in (replace(b, uses=b.uses[1:]), replace(b, uses=b.uses[::-1]), replace(b, status="CLOSED")):
        assert not opposite_spines((a, other), graph.loops)


def test_successive_coplanar_pairs_do_not_imply_a_plane_for_the_whole_spine():
    source = _wall(tilt=.05).source_snapshot
    vertices = dict(source.vertices)
    for key in ("v30", "v31"):
        vertices[key] = replace(vertices[key], position=(0., 1., vertices[key].position[2]))
    ctx = run_pass_1_relations(run_pass_0(replace(source, vertices=vertices)))
    graph = inspect_chain_structure(ctx)
    assert all(l.plane.status == "PLANAR" for l in graph.links if l.status == "CONTINUES")
    a, b = next(pair for pair in graph.opposite_spines if pair[0].status == "OPEN")
    assert {(s.plane.status, s.straighten_candidate, len(s.ribs)) for s in (a, b)} == {
        ("PLANAR", True, 6), ("NONPLANAR", False, 0)}


def test_sections_reject_incomplete_or_competing_evidence_for_the_whole_pair():
    graph = inspect_chain_structure(_wall())
    pair, = (p for p in graph.opposite_spines if len(p[0].uses) > 1)
    assert spine_sections(iter(graph.opposite_spines), graph.loops) == graph.spine_sections
    assert not spine_sections((pair, pair), graph.loops)
    last = pair[0].uses[-1].loop_id
    for copies in (0, 2):
        loops = tuple(replace(s, opposites=s.opposites * copies) if s.loop.id == last else s for s in graph.loops)
        assert not spine_sections((pair,), loops)


@pytest.mark.parametrize("field", ("first_directional_evidence_id", "first_patch_chain_id",
                                    "patch_adjacency_id", "scaffold_node_id"))
def test_a_missing_crossing_reference_cannot_prove_a_continuation(field):
    ctx = _wall()
    rel = ctx.relation_snapshot
    families = tuple(replace(f, crossing_records=tuple(
        replace(c, **{field: "missing"}) if c.kind == "SCAFFOLD_NODE" else c
        for c in f.crossing_records)) for f in rel.connected_direction_families)
    graph = inspect_chain_structure(replace(ctx, relation_snapshot=replace(rel, connected_direction_families=families)))
    assert sum(l.status == "NO_CROSSING" for l in graph.links) == 4
    assert not any(s.status == "OPEN" for s in graph.spines)


def test_inspection_opt_in_indexes_paths_without_reclassifying_loop_uses():
    ctx = _wall()
    assert "structure" not in inspect_pipeline_context(ctx)
    report = json.loads(json.dumps(inspect_pipeline_context(ctx, "structure"), allow_nan=False))["structure"]
    assert report["uses"].keys() == ctx.topology_snapshot.patch_chains.keys()
    a, b = next(p for p in report["opposite_spines"] if report["spines"][p[0]]["status"] == "OPEN")
    assert [s["first"] for s in report["spine_sections"]] == report["spines"][a]["uses"]
    assert [s["second"] for s in report["spine_sections"]] == report["spines"][b]["uses"][::-1]
    for index in (a, b):
        for uid in report["spines"][index]["uses"]:
            use = report["uses"][uid]
            assert index in report["patches"][use["patch"]]["spines"]
            assert uid in report["loops"][use["loop"]]["uses"]


def test_family_evidence_cannot_be_inferred_from_coplanarity_or_replaced_by_a_duplicate():
    ctx = _wall()
    rel = ctx.relation_snapshot
    for count, reason in ((0, "NO_CROSSING"), (2, "AMBIGUOUS")):
        updated = replace(rel, connected_direction_families=rel.connected_direction_families * count)
        graph = inspect_chain_structure(replace(ctx, relation_snapshot=updated))
        assert sum(l.status == reason for l in graph.links) == 4
        assert all(s.status == "SINGLE" for s in graph.spines)


def test_tapered_envelope_and_rectangular_inner_loop_on_one_patch():
    context = _window(n=7, taper=.05)
    graph = inspect_chain_structure(context)
    wall, opening = (s for s in graph.loops if s.status == "FOUR_SIDED")
    for loop, status in ((wall, ["ORTHOGONAL"] * 2 + ["TURN"] * 2), (opening, ["ORTHOGONAL"] * 4)):
        links = [l for l in graph.links if l.hinge is None and l.before.loop_id == loop.loop.id]
        assert sorted(l.status for l in links) == status
        if loop is opening:
            assert all(l.angle == pytest.approx(1.5 * pi) for l in links)
    assert not graph.belts and not graph.openings


def test_no_automatic_opening_of_a_closed_contour_or_union_across_a_self_seam():
    closed = run_pass_1_relations(run_pass_0(make_closed_shared_boundary_loop_source()))
    ring, = inspect_chain_structure(closed).spines
    assert ring.status == "CLOSED" and len(ring.uses) == 1 and not ring.straighten_candidate
    opened = run_pass_1_relations(run_pass_0(make_segmented_cylinder_tube_without_caps_with_one_seam_source()))
    paths = inspect_chain_structure(opened).spines
    assert len(paths) == 4 and all(s.status == "SINGLE" for s in paths)
    assert len({s.uses[0].chain_id for s in paths}) == 3
    assert len({s.uses[0].id for s in paths}) == 4


def test_closed_bevel_ring_has_no_preferred_cut_and_no_filter_feedback():
    ctx, binding = _cube()
    graph = inspect_chain_structure(ctx, binding)
    rings = [s for s in graph.spines if s.status == "CLOSED"]
    assert len(rings) == 6
    assert all(len(s.uses) == 8 and not s.straighten_candidate for s in rings)
    assert graph.spines == inspect_chain_structure(ctx).spines
    assert not any(s.deviations for s in graph.spines)
    assert len(graph.belts) == 3
    filtered = run_pass_3_filters(run_pass_2_features(ctx))
    assert inspect_chain_structure(filtered, binding) == graph
    assert ctx.filter_snapshot is None and ctx.feature_snapshot is None
    assert all(o.status == "NOT_INNER_CONTOUR" for o in graph.openings)


def _bend(x, y, z):
    # Offset two corners on both sides. Shear the caps to leave just
    # one pair of opposite four-use runs, each crossing three seams.
    shear = .01 * x if abs(x) == 1 else 0.
    return x + .01 * (y < 0 and z < 0) + .005 * (y == -1 and z > 0), y + shear, z + shear


def test_paired_belts_extend_only_the_matching_runs_and_preserve_turns():
    ctx, binding = _cube(transform=_bend)
    strict = inspect_chain_structure(ctx)
    graph = inspect_chain_structure(ctx, binding)
    assert (graph.loops, graph.links) == (strict.loops, strict.links)
    runs, = (p for p in strict.opposite_spines if p[0].status == "OPEN")
    cycles, = (p for p in graph.opposite_spines if p[0].status == "CLOSED")
    assert [s for s in graph.spines if len(s.uses) > 1] == list(cycles)
    ids = [u.id for s in graph.spines for u in s.uses]
    assert len(ids) == len(set(ids)) == sum(len(s.uses) for s in strict.spines)
    report = inspect_pipeline_context(ctx, "structure", binding=binding)["structure"]
    for run, cycle in zip(runs, cycles):
        assert len(cycle.deviations) == len(run.uses) == 4
        assert cycle.uses == run.uses + cycle.deviations
        assert run.plane.status == "PLANAR" and cycle.plane.status == "NONPLANAR"
        assert not cycle.straighten_candidate
        assert all(ctx.topology_snapshot.patch_chains[u.id] is u for u in cycle.uses)
        row = report["spines"][graph.spines.index(cycle)]
        assert row["deviations"] == [u.id for u in cycle.deviations]
        assert set(row["ribs"]) == {r.id for s in strict.spines if s.uses[0] in cycle.uses for r in s.ribs}
        for i, use in enumerate(cycle.uses):
            link, = (l for l in graph.links if l.before is cycle.uses[i - 1] and l.after is use)
            assert link.crossing.kind == "SCAFFOLD_NODE"
            assert link.status == ("CONTINUES" if 0 < i < 4 else "TURN")


def test_sections_keep_both_transverse_uses_at_turns_and_curved_sides(monkeypatch):
    ctx, binding = _cube(transform=_bend)
    original = inspect_chain_structure(ctx, binding)
    side = original.spine_sections[0].start
    loops = tuple(replace(loop, side_status=tuple("SIDE_TURNS" if u is side else status
                                                for u, status in zip(loop.uses, loop.side_status)))
                  for loop in original.loops)
    monkeypatch.setattr("scaffold_core.pipeline.inspection.loop_sides", lambda context: loops)
    graph = inspect_chain_structure(ctx, binding)
    sections = graph.spine_sections
    assert len(sections) == 8 and sections == original.spine_sections
    assert len({u.id for s in sections for u in (s.start, s.end)}) == 16
    for i, s in enumerate(sections):
        assert sections[i - 1].end.chain_id == s.start.chain_id
        assert sections[i - 1].end.orientation_sign == -s.start.orientation_sign
    corners = {(s.start.id, s.first.id) for s in sections} | {(s.first.id, s.end.id) for s in sections}
    assert {"TURN", "NOT_TWO_LINES"} <= {l.status for l in graph.links if (l.before.id, l.after.id) in corners}


def test_opposite_runs_around_a_window_do_not_complete_exterior_spines(monkeypatch):
    monkeypatch.setattr(test_belt_openings, "_cube", lambda omit: _cube(omit, transform=_bend))
    ctx, binding = test_belt_openings._window(with_binding=True)
    graph = inspect_chain_structure(ctx, binding)
    assert any(o.status == "THROUGH_OPENING" for o in graph.openings)
    assert any(a.status == "OPEN" and len(a.uses) == 4 for a, b in graph.opposite_spines)
    assert graph.spines == inspect_chain_structure(ctx).spines


@pytest.mark.parametrize("copies", (0, 2))
def test_missing_or_duplicated_crossing_on_one_turn_preserves_both_strict_paths(copies):
    ctx, binding = _cube(transform=_bend)
    strict = inspect_chain_structure(ctx)
    run = next(s for s in strict.spines if s.status == "OPEN")
    turn, = (l for l in strict.links if l.before is run.uses[-1] and l.hinge is not None)
    assert turn.status == "TURN" and turn.crossing
    rel = ctx.relation_snapshot
    families = tuple(replace(f, crossing_records=tuple(
        c for c in f.crossing_records for _ in range(copies if c is turn.crossing else 1)))
        for f in rel.connected_direction_families)
    broken = replace(ctx, relation_snapshot=replace(rel, connected_direction_families=families))
    assert inspect_chain_structure(broken, binding).spines == strict.spines


def test_support_winding_partial_terminal_and_competing_pairs_cannot_prove_a_ring():
    ctx, binding = _cube(transform=_bend)
    strict = inspect_chain_structure(ctx)
    graph = inspect_chain_structure(ctx, binding)
    run = next(s for s in strict.spines if s.status == "OPEN")
    pair, = (p for p in graph.belts if any(s.incoming.use is run.uses[0] for b in p.belts for s in b.steps))
    first, *others = pair.supports
    a, b = pair.belts
    step, *rest = a.steps
    partial = replace(step, profile=replace(step.profile, end_use=None))
    for pairs in ((pair, pair),
                  (replace(pair, supports=(replace(first, winding="NEGATIVE"), *others)),),
                  (replace(pair, belts=(replace(a, steps=(partial, *rest)), b)),)):
        assert complete_belt_spines(ctx, strict.loops, strict.links, strict.spines, pairs) == strict.spines


def test_no_continuation_without_relation_pass():
    ctx = _wall()
    with pytest.raises(ValueError, match="CHAIN_STRUCTURE_REQUIRES_RELATIONS"):
        inspect_chain_structure(replace(ctx, relation_snapshot=None))
