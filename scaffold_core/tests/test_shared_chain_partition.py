"""
Layer: tests

Rules:
- Test the shared partition through topology, adjacency and UV cuts.
- A shared Chain retains the endpoints and surface reading of each use.
"""

from collections import Counter
from dataclasses import replace

import pytest

from scaffold_core.layer_1_topology.invariants import validate_loop_closure
from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.layer_1_topology.queries import patch_chains_for_chain, patch_chains_in_loop
from scaffold_core.layer_3_relations.model import PatchChainShapeKind
from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
from scaffold_core.pipeline.uv_graph import build_uv_graph
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.chain_shape_surfaces import make_cone_frustum_band_source
from scaffold_core.tests.test_layer_5_runtime import _grid_wall_source
from scaffold_core.user_filters.model import FilterSnapshot, SeamDirective, SeamDirectiveKind


def _check_partition(mesh, expected, reverse):
    if reverse:
        mesh = replace(mesh, selected_face_ids=mesh.selected_face_ids[::-1], marks=mesh.marks[::-1])
    context = run_pass_1_relations(run_pass_0(mesh))
    topology = context.topology_snapshot
    assert not validate_loop_closure(topology)
    assert len(topology.patches) == 2
    seams = {mark.target_id for mark in mesh.marks}
    borders = {e for e, n in Counter(e for f in mesh.faces.values() for e in f.edge_ids).items() if n == 1}
    # Each boundary edge belongs to exactly one Chain. A slit can walk it twice.
    assert Counter(e for c in topology.chains.values() for e in set(c.source_edge_ids)) == Counter(seams | borders)
    walks = Counter(e for u in topology.patch_chains.values() for e in topology.chains[u.chain_id].source_edge_ids)
    assert walks == Counter(borders) + Counter(seams) + Counter(seams)
    adjacencies = context.relation_snapshot.patch_adjacencies.values()
    spans = [frozenset(topology.chains[a.chain_id].source_edge_ids) for a in adjacencies]
    assert Counter(spans) == Counter(map(frozenset, expected))
    for adjacency in adjacencies:
        first, second = patch_chains_for_chain(topology, adjacency.chain_id)
        assert {first.patch_id, second.patch_id} == set(topology.patches)
        assert first.orientation_sign == -second.orientation_sign
    directives = tuple(
        SeamDirective(a.chain_id, a.first_patch_id, a.second_patch_id, SeamDirectiveKind.SPLIT, "test")
        for a in adjacencies
    )
    solve = run_skeleton_solve(replace(context, filter_snapshot=FilterSnapshot(directives=directives)))
    assert not solve.stitched_chain_ids
    assert solve.uv_cut_source_edge_ids == seams
    return context


@pytest.mark.parametrize("reverse", [False, True])
def test_opposite_slits_break_the_shared_boundary_at_both_tips(reverse):
    row = ("e_v10_v11", "e_v11_v12", "e_v12_v13", "e_v13_v14")
    mesh = _grid_wall_source(range(5), range(5), seams=row + ("e_v11_v6", "e_v13_v18"))
    context = _check_partition(mesh, (row[:1], row[1:3], row[3:]), reverse)
    topology = context.topology_snapshot
    for vertex in ("v11", "v13"):
        # Two occurrences on the slit side, one on its uninterrupted twin.
        ends = [u.start_vertex_id for u in topology.patch_chains.values()
                if topology.vertices[u.start_vertex_id].source_vertex_ids == (vertex,)]
        assert len(ends) == len(set(ends)) == 3


@pytest.mark.parametrize("reverse", [False, True])
def test_closed_rim_wraps_across_its_origin_between_two_outer_slits(reverse):
    left = ("e_v16_v17", "e_v16_v23", "e_v23_v30", "e_v30_v31")
    right = ("e_v17_v18", "e_v18_v25", "e_v25_v32", "e_v31_v32")
    mesh = _grid_wall_source(range(7), range(7), seams=left + right + ("e_v10_v17", "e_v31_v38"))
    context = _check_partition(mesh, (left, right), reverse)
    solve = run_skeleton_solve(context)
    stitched, = solve.stitched_chain_ids
    sewn = set(context.topology_snapshot.chains[stitched].source_edge_ids)
    assert sewn in (set(left), set(right))
    assert solve.uv_cut_source_edge_ids == {mark.target_id for mark in mesh.marks} - sewn


@pytest.mark.parametrize("reverse", [False, True])
def test_one_cylinder_rim_keeps_both_surface_readings_and_the_slit_pins(reverse):
    mesh = make_cone_frustum_band_source(top_radius=2.0, capped=True)
    # Start the cap away from the tube's slit to exercise cyclic orientation.
    face = mesh.faces["f_cap"]
    rotated = replace(face, vertex_ids=face.vertex_ids[4:] + face.vertex_ids[:4],
                      edge_ids=face.edge_ids[4:] + face.edge_ids[:4])
    mesh = replace(mesh, faces={**mesh.faces, face.id: rotated})
    context = _check_partition(mesh, (face.edge_ids,), reverse)
    topology = context.topology_snapshot
    rim, = context.relation_snapshot.patch_adjacencies.values()
    cap, tube = sorted(patch_chains_for_chain(topology, rim.chain_id),
                       key=lambda u: len(topology.patches[u.patch_id].source_face_ids))
    assert cap.start_vertex_id == cap.end_vertex_id
    assert topology.vertices[cap.start_vertex_id].source_vertex_ids == ("t4",)
    assert tube.start_vertex_id != tube.end_vertex_id
    pieces = [p for p in context.relation_snapshot.patch_chain_shape_relations if p.chain_id == rim.chain_id]
    assert len(pieces) == 2 and all(len(p.segment_indices) == len(face.edge_ids) for p in pieces)
    assert {p.patch_chain_id: p.kind for p in pieces} == {
        tube.id: PatchChainShapeKind.SURFACE_LINE,
        cap.id: PatchChainShapeKind.SURFACE_CURVE,
    }
    solve = run_skeleton_solve(context)
    graph = build_uv_graph(context, None, solve)
    uses = {n["attrs"]["patch_chain_id"]: n["attrs"] for n in graph["nodes"] if n["kind"] == "pChain"}
    assert uses[tube.id]["surface_pieces"] == uses[cap.id]["twin_surface_pieces"] == ["SURFACE_LINE"]
    assert uses[cap.id]["surface_pieces"] == uses[tube.id]["twin_surface_pieces"] == ["SURFACE_CURVE"]
    pins = {v.vertex_id for v in solve.vertices if v.source_vertex_id == "t0" and v.pinned}
    assert len(pins) == 3 and {tube.start_vertex_id, tube.end_vertex_id} <= pins
    assert not solve.node_frame_mismatches and not solve.axis_parallel_violations


def test_open_degraded_walk_does_not_join_unconnected_border_ends():
    mesh = _grid_wall_source(range(4), range(3), seams=("e_v2_v6", "e_v10_v6"))
    face = mesh.faces["f0"]
    flipped = replace(face, vertex_ids=face.vertex_ids[:1] + face.vertex_ids[:0:-1], edge_ids=face.edge_ids[::-1])
    topology = run_pass_0(replace(mesh, faces={**mesh.faces, face.id: flipped})).topology_snapshot
    walk, = [loop for loop in topology.loops.values()
             if loop.kind is BoundaryLoopKind.DEGRADED and len(loop.patch_chain_ids) == 3]
    first, middle, last = patch_chains_in_loop(topology, walk.id)
    assert first.end_vertex_id == middle.start_vertex_id
    assert middle.end_vertex_id == last.start_vertex_id
    assert last.end_vertex_id != first.start_vertex_id
