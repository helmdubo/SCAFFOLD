"""
Layer: tests

Rules:
- Exercise the complete wall cut plan with real immutable passes and G5.
- Inspect physical cuts, both seam sides and the writer's exact face scope.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from dev.tools.scaffold_graph_debug.snapshot_io import load_source_snapshot
from scaffold_core.layer_0_source.marks import SourceMark, SourceMarkKind
from scaffold_core.pipeline import wall_cut
from scaffold_core.pipeline.wall_cut import plan_wall_cut
from scaffold_core.tests.fixtures.capped_prism import (
    make_capped_decagon_prism_odd_strips_source,
    make_capped_square_prism_all_seams_source,
)
from scaffold_core.tests.fixtures.cylinder_tube import (
    make_cylinder_tube_without_caps_with_one_seam_source,
    make_segmented_cylinder_tube_without_caps_with_one_seam_source,
)
from scaffold_core.tests.fixtures.strip_patches import _mesh
from scaffold_core.user_filters.model import SeamDirective, SeamDirectiveKind


def _segmented():
    source = make_segmented_cylinder_tube_without_caps_with_one_seam_source()
    marks = tuple(SourceMark(SourceMarkKind.SEAM, eid) for eid in source.edges if eid.startswith("e_v"))
    return replace(source, marks=marks)


def _window(depths=()):
    corners = ((0, 0), (4, 0), (4, 3), (0, 3))
    points = {f"{row}{i}": (x, y, z) for row, z in (("b", 0), ("t", 3))
              for i, (x, y) in enumerate(corners)}
    points.update(a=(1, 0, 1), b=(3, 0, 1), c=(3, 0, 2), d=(1, 0, 2))
    faces = {f"wall{i}": (f"t{i}", f"b{i}", f"b{(i + 1) % 4}", f"t{(i + 1) % 4}") for i in range(1, 4)}
    faces.update(top=("t0", "t1", "t2", "t3"), base=("b0", "b3", "b2", "b1"),
                 left=("t0", "b0", "a", "d"), below=("b0", "b1", "b", "a"),
                 right=("b1", "t1", "c", "b"), above=("t1", "t0", "d", "c"))
    seams = [(f"{row}{i}", f"{row}{(i + 1) % 4}") for row in "bt" for i in range(4)]
    seams.extend((f"b{i}", f"t{i}") for i in range(4))
    lo, hi = "a", "d"
    for i, depth in enumerate(depths):
        u, v = f"lo{i}", f"hi{i}"
        points[u], points[v] = (1, depth, 1), (1, depth, 2)
        faces[f"jamb{i}"] = (hi, lo, u, v)
        seams.append((lo, hi))
        lo, hi = u, v
    return _mesh("wall_with_opening", points, faces, seams)


@pytest.mark.parametrize("depths", [(), (.5,), (.25, .5)])
def test_window_keeps_all_jambs_joined_and_the_caps_outside_the_wall(depths):
    source = _window(depths)
    scope = source.faces.keys() - {"base", "top"}
    rims = {f"e_{row}{i}_{row}{j}" for row in "bt" for i, j in [(0, 1), (1, 2), (2, 3), (0, 3)]}
    for edge in ("e_b0_t0", "e_b1_t1", "e_b3_t3"):
        plan = plan_wall_cut(source, {edge})
        _assert_single_cut(plan)
        assert len(plan.wall_patch_ids) == len(plan.wall_chain_ids) == 4 + len(depths)
        assert plan.result.patch_by_source_face.keys() == scope
        assert plan.result.uv_cut_source_edge_ids == rims | {edge}
        assert source == _window(depths)


def test_a_branch_is_not_itself_a_possible_wall_opening():
    with pytest.raises(ValueError, match="WALL_CUT_NOT_ON_CYCLE"):
        plan_wall_cut(_window((.5,)), {"e_a_d"})


def test_a_single_rigid_leaf_at_a_cut_endpoint_follows_only_its_own_side():
    prism = make_capped_square_prism_all_seams_source()
    points = {key: v.position for key, v in prism.vertices.items()}
    for i in (0, 1):
        points[f"u{i}"] = (*points[f"t{i}"][:2], 2)
    faces = {key: f.vertex_ids for key, f in prism.faces.items() if key != "f_cap_top"}
    faces["leaf"] = ("t0", "t1", "u1", "u0")
    source = _mesh("wall_with_leaf", points, faces, [e.vertex_ids for e in prism.edges.values()])
    plan = plan_wall_cut(source, {"e_b0_t0"})
    result = plan.result
    assert result.patch_by_source_face.keys() == faces.keys() - {"f_cap_bottom"}
    assert result.stitched_chain_ids == plan.wall_chain_ids - {plan.chain_id}
    assert "chain:e_t0_t1" in result.stitched_chain_ids
    uv = {v.patch_id: v.uv for v in result.vertices if v.source_vertex_id == "t0"}
    patches = result.patch_by_source_face
    assert uv[patches["leaf"]] == pytest.approx(uv[patches["f0"]])
    assert uv[patches["leaf"]] != pytest.approx(uv[patches["f3"]])


def test_jamb_wider_than_the_opening_must_not_bypass_the_overlap_gate():
    with pytest.raises(ValueError, match="WALL_CUT_STITCH_REFUSED"):
        plan_wall_cut(_window((2.5,)), {"e_b2_t2"})


def test_warped_jamb_cannot_claim_a_rigid_branch():
    source = _window((.5,))
    corner = replace(source.vertices["hi0"], position=(1.1, .5, 2))
    source = replace(source, vertices={**source.vertices, corner.id: corner})
    with pytest.raises(ValueError, match="WALL_CUT_BRANCH_NOT_RIGID"):
        plan_wall_cut(source, {"e_b2_t2"})


def test_explicitly_split_jamb_is_outside_the_local_quilt(monkeypatch):
    source = _window((.5,))
    filters = wall_cut.run_pass_3_filters

    def split_jamb(context, options):
        full = filters(context, options)
        snapshot = full.filter_snapshot
        jamb = next(a for a in full.relation_snapshot.patch_adjacencies.values() if a.chain_id == "chain:e_a_d")
        split = SeamDirective(jamb.chain_id, jamb.first_patch_id, jamb.second_patch_id,
                              SeamDirectiveKind.SPLIT, "protected reveal")
        return replace(full, filter_snapshot=replace(snapshot, directives=(*snapshot.directives, split)))

    monkeypatch.setattr(wall_cut, "run_pass_3_filters", split_jamb)
    plan = plan_wall_cut(source, {"e_b0_t0"})
    _assert_single_cut(plan)
    assert "jamb0" not in plan.result.patch_by_source_face
    assert "e_a_d" in plan.result.uv_cut_source_edge_ids
    assert "chain:e_a_d" not in plan.wall_chain_ids


def _assert_single_cut(plan):
    result = plan.result
    assert len(result.assembly.islands) == len(result.skeletons) == 1
    assert set(result.assembly.islands[0].patch_ids) == plan.wall_patch_ids
    assert result.stitched_chain_ids == plan.wall_chain_ids - {plan.chain_id}
    assert set(result.uv_cut_chain_ids) & plan.wall_chain_ids == {plan.chain_id}
    assert not result.axis_parallel_violations and not result.seam_length_mismatches
    assert not result.rail_frame_conflicts and not result.node_frame_mismatches
    assert all(v.patch_id in plan.wall_patch_ids and v.pinned for v in result.vertices)
    for cid in plan.wall_chain_ids:
        for vid in plan.context.geometry_facts.chain_facts[cid].source_vertex_run:
            left, right = [v.uv for v in result.vertices if v.source_vertex_id == vid]
            if cid == plan.chain_id:
                assert left != pytest.approx(right)
            else:
                assert left == pytest.approx(right)


@pytest.mark.parametrize("edge", ["e_v0", "e_v1", "e_v2", "e_v3"])
def test_cube_opens_at_the_requested_chain_and_keeps_both_rims(edge):
    source = make_capped_square_prism_all_seams_source()
    original = make_capped_square_prism_all_seams_source()
    plan = plan_wall_cut(source, {edge})
    _assert_single_cut(plan)
    assert plan.context.source_snapshot is source and source == original
    assert len(plan.context.topology_snapshot.patches) == 6
    assert len(plan.wall_patch_ids) == 4
    assert all(d.chain_id != plan.chain_id for d in plan.context.filter_snapshot.directives)
    assert plan.result.uv_cut_source_edge_ids == {edge} | {e for e in source.edges if not e.startswith("e_v")}
    assert plan.result.patch_by_source_face.keys() == {"f0", "f1", "f2", "f3"}
    assert {f for f, _ in plan.result.vertex_by_face_corner} == plan.result.patch_by_source_face.keys()
    assert len(plan.result.vertices) == 16


def test_two_curved_walls_are_a_cycle_with_two_different_shared_chains():
    source = make_capped_decagon_prism_odd_strips_source()
    plan = plan_wall_cut(source, {"e_v5"})
    _assert_single_cut(plan)
    assert len(plan.wall_patch_ids) == len(plan.wall_chain_ids) == 2
    assert len(plan.result.patch_by_source_face) == 10
    assert plan.result.uv_cut_source_edge_ids == source.edges.keys() - {f"e_v{i}" for i in range(10) if i != 5}


@pytest.mark.parametrize("edge", ["e18", "e36", "e51", "e66", "e78", "e90"])
def test_rotated_artist_cylinder_opens_on_each_of_the_six_physical_seams(edge):
    source = load_source_snapshot(Path(__file__).parent / "data" / "artist_cyl_multiseam.json")
    plan = plan_wall_cut(source, {edge}, world_up=(0.651, -0.401, -0.644))
    _assert_single_cut(plan)
    assert len(plan.wall_patch_ids) == 6 and len(plan.result.vertices) == 76
    assert len(plan.result.uv_cut_source_edge_ids) == 65 and edge in plan.result.uv_cut_source_edge_ids
    assert plan.result.residual_max < 1e-6


def test_segment_selection_expands_to_whole_chain_and_isolates_a_second_belt():
    first, second = make_capped_square_prism_all_seams_source(), _segmented()
    faces = {**first.faces, **second.faces}
    both = replace(first, faces=faces, selected_face_ids=tuple(faces), marks=first.marks + second.marks,
                   vertices={**first.vertices, **second.vertices}, edges={**first.edges, **second.edges})
    for selection in ({"e_va_bot"}, {"e_va_top"}, {"e_va_bot", "e_va_top"}):
        plan = plan_wall_cut(both, selection)
        _assert_single_cut(plan)
        assert len(plan.context.topology_snapshot.patches) == 10
        assert plan.result.uv_cut_source_edge_ids == {"e_va_bot", "e_va_top"}
        assert plan.result.patch_by_source_face.keys() == second.faces.keys()
        assert {fid for fid, _ in plan.result.vertex_by_face_corner} == second.faces.keys()
        assert len(plan.result.vertices) == 24
        assert plan.result == plan_wall_cut(second, {"e_va_bot"}).result


@pytest.mark.parametrize(("edges", "reason"), [
    (set(), "INVALID_SELECTION"),
    ({"missing"}, "INVALID_SELECTION"),
    ({"e_v0", "e_v5"}, "MULTIPLE_CHAINS"),
    ({"e_v1"}, "NOT_A_CHAIN"),
    ({"e_v0", "e_v1"}, "NOT_A_CHAIN"),
    ({"e_t0"}, "NOT_BETWEEN_WALLS"),
])
def test_refuse_ambiguous_or_nonwall_selection(edges, reason):
    with pytest.raises(ValueError, match=f"^WALL_CUT_{reason}$"):
        plan_wall_cut(make_capped_decagon_prism_odd_strips_source(), edges)


def test_refuse_partial_scope_invalid_up_and_self_seam():
    cube = make_capped_square_prism_all_seams_source()
    for selection in ((), ("f0", "f1", "f2", "f3")):
        with pytest.raises(ValueError, match="WALL_CUT_FULL_MESH_REQUIRED"):
            plan_wall_cut(replace(cube, selected_face_ids=selection), {"e_v0"})
    for up in (None, (0, 0, 0), (0, float("nan"), 1)):
        with pytest.raises(ValueError, match="WALL_CUT_INVALID_UP"):
            plan_wall_cut(cube, {"e_v0"}, world_up=up)
    with pytest.raises(ValueError, match="WALL_CUT_NOT_BETWEEN_WALLS"):
        plan_wall_cut(make_cylinder_tube_without_caps_with_one_seam_source(), {"e_v0"})


def test_refuse_broken_ring_or_a_branch_to_another_row():
    source = _segmented()
    faces = {f: face for f, face in source.faces.items() if not f.startswith("f_cd")}
    with pytest.raises(ValueError, match="WALL_CUT_NOT_A_CLOSED_BELT"):
        plan_wall_cut(replace(source, faces=faces, selected_face_ids=tuple(faces)), {"e_va_top"})
    cross = tuple(SourceMark(SourceMarkKind.SEAM, e) for e in source.edges if e.startswith("e_mid"))
    with pytest.raises(ValueError, match="WALL_CUT_NOT_A_CLOSED_BELT"):
        plan_wall_cut(replace(source, marks=source.marks + cross), {"e_va_top"})


@pytest.mark.parametrize("edge", ["e_v0", "e_v3"])
def test_mobius_strip_has_a_patch_cycle_and_zero_euler_characteristic_but_is_not_a_belt(edge):
    source = make_capped_square_prism_all_seams_source()

    def twist(element):
        ids = tuple({"t0": "b0", "b0": "t0"}.get(v, v) for v in element.vertex_ids)
        return replace(element, vertex_ids=ids)

    faces = {f: face for f, face in source.faces.items() if not f.startswith("f_cap")}
    faces["f3"] = twist(faces["f3"])
    edges = dict(source.edges)
    for eid in ("e_t3", "e_b3"):
        edges[eid] = twist(edges[eid])
    strip = replace(source, faces=faces, selected_face_ids=tuple(faces), edges=edges)
    with pytest.raises(ValueError, match="WALL_CUT_INCONSISTENT_WINDING"):
        plan_wall_cut(strip, {edge})


@pytest.mark.parametrize(("offset", "reason"), [(0.11, "CHAIN_NOT_VERTICAL"), (0.01, "STITCH_REFUSED")])
def test_a_vertical_chord_cannot_hide_tilted_segments_or_override_the_g5_defect_gate(offset, reason):
    source = _segmented()
    moved = replace(source.vertices["v_a_m"], position=(1 + offset, 0, 1))
    with pytest.raises(ValueError, match=f"^WALL_CUT_{reason}$"):
        plan_wall_cut(replace(source, vertices={**source.vertices, moved.id: moved}), {"e_vb_top"})


def test_a_collapsed_wall_is_refused_even_when_g5_could_pin_the_remaining_walls():
    source = make_capped_square_prism_all_seams_source()
    vertices = dict(source.vertices)
    for row in ("t", "b"):
        vertices[row + "1"] = replace(vertices[row + "1"], position=vertices[row + "0"].position)
    with pytest.raises(ValueError, match="WALL_CUT_DEGRADED_GEOMETRY"):
        plan_wall_cut(replace(source, vertices=vertices), {"e_v0"})


def test_local_chain_id_alone_cannot_identify_the_full_mesh_seam(monkeypatch):
    source = make_capped_square_prism_all_seams_source()
    build = wall_cut.run_pass_2_features

    def drift(context):
        local = build(context)
        if len(local.source_snapshot.faces) == 6:
            return local
        topology = local.topology_snapshot
        chains = dict(topology.chains)
        cid = next(k for k, c in chains.items() if "e_v1" in c.source_edge_ids)
        chains[cid] = replace(chains[cid], source_edge_ids=("e_v3",))
        return replace(local, topology_snapshot=replace(topology, chains=chains))

    monkeypatch.setattr(wall_cut, "run_pass_2_features", drift)
    with pytest.raises(ValueError, match="WALL_CUT_STRUCTURE_CHANGED"):
        plan_wall_cut(source, {"e_v0"})
