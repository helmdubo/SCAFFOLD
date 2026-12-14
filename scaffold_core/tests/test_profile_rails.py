"""
Layer: tests

Rules:
- A mitred moulding has two complete rails per panel and a return at each end.
- The cross sections may slip along a rail unless Straighten was requested.
"""

from dataclasses import FrozenInstanceError, replace

import pytest

from scaffold_core.layer_4_features.model import FeatureOptions
from scaffold_core.layer_5_runtime.conformal import solve_conformal
from scaffold_core.layer_5_runtime.islands import build_islands, compile_quilt_topology
from scaffold_core.layer_5_runtime.pins import solve_quilt_topology
from scaffold_core.layer_5_runtime.quilt_fill import refine_quilts
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features
from scaffold_core.pipeline.profile_rails import _matches, apply_profile_rails, plan_profile_rails
from scaffold_core.tests.fixtures.strip_patches import _mesh
from scaffold_core.tests.test_quilt_fill import _case


def _ring(change=0, reverse=False):
    # Each side ends in a narrow return. The mitres move inwards by one unit.
    points, faces, seams = {}, {}, []
    for i, (x, y) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
        n = (i + 1) % 4
        for j, radius in enumerate((5, 5, 4, 4)):
            r = radius + (change if i == 1 and j == 2 else 0)
            points[f"a{i}{j}"] = (r*x, r*y, float(j))
            points[f"b{i}{j}"] = (r*x + .1*y, r*y - .1*x, float(j))
            if j:
                a, b = f"a{i}{j-1}", f"a{i}{j}"
                seams.append((a, b))
                faces[f"f{i}{j}"] = (a, f"b{n}{j-1}", f"b{n}{j}", b)
                faces[f"g{i}{j}"] = (f"b{n}{j-1}", f"a{n}{j-1}", f"a{n}{j}", f"b{n}{j}")
    if reverse:
        faces = {k: v[::-1] for k, v in reversed(faces.items())}
    return _mesh("moulding", points, faces, seams)


def _solve(source, straighten):
    plan = run_pass_2_features(run_pass_1_relations(run_pass_0(source)), FeatureOptions(straighten_strips=straighten))
    topology = compile_quilt_topology(plan.topology_snapshot, build_islands(plan))
    profiles = plan_profile_rails(plan, topology)
    return plan, solve_quilt_topology(plan, topology, structural_rows=True), profiles


def test_plan_is_frozen_before_solve_and_transfer_never_repeats_recognition(monkeypatch):
    context = run_pass_2_features(run_pass_1_relations(run_pass_0(_ring())), FeatureOptions(straighten_strips=True))
    topology = compile_quilt_topology(context.topology_snapshot, build_islands(context))
    profiles = plan_profile_rails(context, topology)
    assert len(profiles.proposals) == 4 and not profiles.diagnostics
    assert len({p.profile_steps for p in profiles.proposals}) == 1
    for proposal in profiles.proposals:
        assert len(proposal.profile_steps) == len(proposal.rows) - 1
        assert len(proposal.rail_steps) == len(proposal.strongest_rail) - 1
        assert min(*proposal.profile_steps, *proposal.rail_steps) > 0
        assert proposal.strongest_rail in (proposal.rows[0], proposal.rows[-1])
    with pytest.raises(FrozenInstanceError):
        profiles.proposals[0].rows = ()
    assert {profiles, plan_profile_rails(context, topology)} == {profiles}

    def repeated(*args):
        pytest.fail("Transfer must only consume the selected profile proposal")

    for name in ("_matches", "_steps", "_panel", "_orient_panels", "plan_profile_rails"):
        monkeypatch.setattr(f"scaffold_core.pipeline.profile_rails.{name}", repeated)
    solved = solve_quilt_topology(context, topology)
    result, notes = apply_profile_rails(context, solved, profiles)
    assert all(s.profile_grid_pinned for s in result.constraints)
    assert len(notes) == 4


def test_cut_and_occurrence_changes_refuse_the_whole_transfer():
    context, solved, profiles = _solve(_ring(), True)
    assembly = solved.assembly
    decision, *rest = assembly.decisions
    changed = replace(assembly, decisions=(replace(decision, accepted=True), *rest))
    assert not plan_profile_rails(context, compile_quilt_topology(context.topology_snapshot, changed)).proposals
    cuts = tuple(c for c in solved.uv_cut_chain_ids if c != decision.chain_id)
    stale = replace(solved, uv_cut_chain_ids=cuts)
    result, notes = apply_profile_rails(context, stale, profiles)
    assert result is stale and len(notes) == 1 and notes[0].endswith("CUT_MISMATCH")
    corners = dict(solved.vertex_by_face_corner)
    corners.popitem()
    stale = replace(solved, vertex_by_face_corner=corners)
    result, notes = apply_profile_rails(context, stale, profiles)
    assert result is stale and len(notes) == 1 and notes[0].endswith("OCCURRENCE_MISMATCH")


def test_ordinary_transfer_keeps_strongest_full_rail_and_frees_only_the_ends():
    plan, original, profiles = _solve(_ring(), False)
    result, notes = apply_profile_rails(plan, original, profiles)
    assert len(notes) == 4 and all(n.startswith("PROFILE_RAIL_RELEASED ") for n in notes)
    assert len(original.vertices) == 40 and len(result.vertices) == 12
    assert set(result.vertices) < set(original.vertices)
    assert {p.source_vertex_id for p in result.vertices if p.patch_id == result.patch_by_source_face["f01"]} == {
        "a00", "b10", "a10"}
    assert result.assembly is original.assembly and result.skeletons is original.skeletons
    assert result.uv_cut_source_edge_ids == original.uv_cut_source_edge_ids
    for before, after in zip(original.constraints, result.constraints):
        for old, run in zip(before.runs, after.runs):
            if run.parent_chain_id in result.uv_cut_chain_ids:
                assert run.kind in ("FREE", "OBLIQUE")
            else:
                assert run is old and run.kind == "SHARED_B"
    assert apply_profile_rails(plan, result, profiles)[0] is result


def test_conformal_can_recover_the_mitre_displacement():
    pytest.importorskip("numpy")
    source = _ring()
    result, _ = apply_profile_rails(*_solve(source, False))
    grid, _ = apply_profile_rails(*_solve(source, True))
    patch = result.patch_by_source_face["f01"]
    start = {p.source_vertex_id: p.uv for p in grid.vertices if p.patch_id == patch}
    vertices = list(start)
    xyz = [source.vertices[v].position for v in vertices]
    anchors = {vertices.index(p.source_vertex_id): p.uv for p in result.vertices if p.patch_id == patch}
    triangles = []
    for f, face in source.faces.items():
        if result.patch_by_source_face[f] == patch:
            a, b, c, d = map(vertices.index, face.vertex_ids)
            triangles.extend(((a, b, c), (a, c, d)))
    filled = solve_conformal(xyz, triangles, tuple(start.values()), anchors=anchors,
                             shape_weight=0., proximity=0., density=1.)
    assert filled.reason is None
    uv = dict(zip(vertices, filled.uv))
    assert start["a03"][0] == start["a00"][0]
    assert uv["a03"][0] - uv["a00"][0] == pytest.approx(1., abs=.01)


@pytest.mark.parametrize("reverse", (False, True))
def test_straighten_preserves_winding_and_every_grid_station(reverse):
    source = _ring(reverse=reverse)
    original_plan, original, profiles = _solve(source, True)
    result, notes = apply_profile_rails(original_plan, original, profiles)
    assert len(notes) == 4 and all(n.startswith("PROFILE_RAIL_RECTANGLE ") for n in notes)
    assert result.assembly is original.assembly
    for before, after in zip(original.constraints, result.constraints):
        assert after.profile_rows and len(after.profile_rows[1]) == 4
        assert after == replace(before, profile_grid_pinned=True, profile_rows=after.profile_rows)
    assert not any(s.profile_grid_pinned for s in original.constraints)
    assert apply_profile_rails(original_plan, result, profiles)[0] is result
    by_site = {(pin.patch_id, pin.vertex_id): pin.uv for pin in result.vertices}
    assert len(by_site) == 48
    for f, face in source.faces.items():
        patch = result.patch_by_source_face[f]
        uv = [by_site[patch, result.vertex_by_face_corner[f, v]] for v in face.vertex_ids]
        assert len({x for x, y in uv}) == len({y for x, y in uv}) == 2
        assert sum(a*d - b*c for (a, b), (c, d) in zip(uv, uv[1:] + uv[:1])) > 0


@pytest.mark.parametrize("straighten", (False, True))
@pytest.mark.parametrize("change", (2, -.8))
def test_mismatched_bends_or_one_sided_return_refuse_whole_band(straighten, change):
    plan, original, profiles = _solve(_ring(change=change), straighten)
    assert not profiles.proposals and profiles.diagnostics[0].endswith("SECTION_MISMATCH")
    result, notes = apply_profile_rails(plan, original, profiles)
    assert result is original and notes[0].endswith("SECTION_MISMATCH")


def test_different_spacing_with_unambiguous_correspondence_still_accepts_straighten():
    plan, original, profiles = _solve(_ring(change=-.3), True)
    result, notes = apply_profile_rails(plan, original, profiles)
    assert result is not original and len(notes) == 4


def test_roundoff_at_right_angle_does_not_invent_a_return():
    def section(x, noise):
        return ((x, 0., 0.), (x, 0., 1.), (x, 1., 1. + noise), (x, 1., 2. + noise))
    assert _matches(section(0., 1.e-9), section(10., -1.e-9))


def test_refinement_never_reimposes_old_run_equations_on_an_approved_grid():
    result, faces, xyz, tris, seed = _case()
    result.constraints[0].profile_grid_pinned = True
    assert refine_quilts(result, faces, xyz, tris, seed, None, strip_rows=True) == (seed, {}, {})


@pytest.mark.parametrize("straighten", (False, True))
def test_planar_trapezoid_is_untouched(straighten):
    points = dict(a=(0., 0., 0.), b=(4., 0., 0.), c=(3.9, 1., 0.), d=(0., 1., 0.))
    plan, original, profiles = _solve(_mesh("taper", points, {"face": tuple("abcd")}), straighten)
    assert not profiles.proposals
    assert apply_profile_rails(plan, original, profiles)[0] is original


def test_never_override_a_guide_or_a_partially_held_pair():
    plan, original, profiles = _solve(_ring(), False)
    first, second, *rest = original.constraints
    protected = replace(original, constraints=(replace(first, frame="LADDER"), second, *rest),
                        vertices=tuple(p for p in original.vertices
                                       if p.island_id != second.island_id or p.source_vertex_id != "a10"))
    result, notes = apply_profile_rails(plan, protected, profiles)
    assert any(n.endswith("EXISTING_GUIDE") for n in notes)
    assert any(n.endswith("COMPLETE_RAILS 1/2") for n in notes)
    for island in (first.island_id, second.island_id):
        assert {p for p in result.vertices if p.island_id == island} == {
            p for p in protected.vertices if p.island_id == island}
