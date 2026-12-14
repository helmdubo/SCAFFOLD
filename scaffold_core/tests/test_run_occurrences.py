"""
Layer: tests

Rules:
- Prove the face fan of each run end independently of its pin status.
- A repeated source vertex inside a slit is not one shared solve node.
"""

from collections import Counter
from dataclasses import replace

from scaffold_core.ids import SourceVertexId
from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
from scaffold_core.layer_5_runtime.skeleton import _run_path
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.cylinder_tube import make_segmented_cylinder_tube_without_caps_with_one_seam_source
from scaffold_core.tests.test_layer_5_runtime import _grid_wall_source, _solve


def _ends(result, source):
    return [(run, end) for group in result.constraints for run in group.runs
            for end in (run.start, run.end) if end.source_vertex_id == source]


def test_one_patch_chain_walks_a_bent_slit_in_both_directions():
    seams = ("e_v7_v8", "e_v12_v7")
    mesh = _grid_wall_source(range(5), range(5), seams=seams)
    result = _solve(mesh)
    assert result.uv_cut_source_edge_ids == set(seams)
    ends = _ends(result, "v7")
    assert len({run.patch_chain_id for run, _ in ends}) == 1
    outer = result.vertex_by_face_corner["f2", "v7"]
    assert outer == result.vertex_by_face_corner["f5", "v7"]
    inner = result.vertex_by_face_corner["f6", "v7"]
    assert inner != outer
    assert Counter(v.vertex_id for _, v in ends) == {outer: 2, inner: 2}
    assert len({v.node_id for _, v in ends}) == 2
    assert len({(v.node_id, v.vertex_id) for _, v in ends}) == 2
    assert result.constraints == _solve(replace(mesh, marks=mesh.marks[::-1])).constraints


def test_kink_in_a_self_seam_keeps_oppositely_walked_run_ends_on_their_own_sides():
    mesh = make_segmented_cylinder_tube_without_caps_with_one_seam_source()
    mid = SourceVertexId("v_a_m")
    vertices = {**mesh.vertices, mid: replace(mesh.vertices[mid], position=(1.5, 0.0, 1.0))}
    result = _solve(replace(mesh, vertices=vertices))
    ends = _ends(result, mid)
    assert len(ends) == 4
    assert len({run.patch_chain_id for run, _ in ends}) == 2
    assert len({v.node_id for _, v in ends}) == 2
    assert len({v.vertex_id for _, v in ends}) == 2
    for run, end in ends:
        assert "MISSING_OCCURRENCE" not in run.issues
        rim = run.end if end == run.start else run.start
        (face,) = [f for (f, source), vertex in result.vertex_by_face_corner.items()
                   if source == rim.source_vertex_id and vertex == rim.vertex_id]
        assert end.vertex_id == result.vertex_by_face_corner[face, mid]


def test_a_missing_fan_does_not_borrow_the_other_side_of_a_slit():
    mesh = _grid_wall_source(range(5), range(5), seams=("e_v7_v8", "e_v12_v7"))
    ctx = run_pass_1_relations(run_pass_0(mesh))
    fans = {k: f for k, f in ctx.geometry_facts.local_face_fan_facts.items()
            if not (f.source_vertex_id == "v7" and "f6" in f.source_face_ids)}
    result = run_skeleton_solve(replace(ctx, geometry_facts=replace(ctx.geometry_facts, local_face_fan_facts=fans)))
    ends = _ends(result, "v7")
    assert Counter(v.vertex_id for _, v in ends) == {None: 2, result.vertex_by_face_corner["f2", "v7"]: 2}
    assert sum("MISSING_OCCURRENCE" in r.issues for r, _ in ends) == 2
    assert len({v.node_id for _, v in ends}) == 3


def test_run_positions_are_physical_steps_even_if_segment_ids_are_sparse():
    mesh = _grid_wall_source(range(5), range(5), seams=("e_v12_v7", "e_v2_v7"))
    ctx = run_pass_1_relations(run_pass_0(mesh))
    e = next(r for r in ctx.relation_snapshot.patch_chain_directional_evidence
             if r.start_source_vertex_id == "v12" and r.end_source_vertex_id == "v2")
    geom = ctx.geometry_facts
    path = _run_path(e, geom)
    assert path == [(1.0, 2, "v7"), (1.0, 3, "v2")]
    chain = geom.chain_facts[e.parent_chain_id]
    sparse = replace(chain, segments=tuple(replace(s, segment_index=10 + 2 * s.segment_index) for s in chain.segments))
    changed = replace(geom, chain_facts={e.parent_chain_id: sparse})
    assert _run_path(replace(e, segment_indices=(14, 16)), changed) == path
    assert _run_path(replace(e, segment_indices=(14, 15)), changed) is None
