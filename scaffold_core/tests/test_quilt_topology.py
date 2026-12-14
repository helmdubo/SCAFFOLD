"""
Layer: tests

Rules:
- Select the tree and physical cuts before the solve and reuse them by identity.
- Keep the original solve entry point available to local commands.
"""

from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

import pytest

from scaffold_core.layer_5_runtime import islands, pins
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.quad_ladders import _mesh, make_quad_grid_with_inner_seam_source
from scaffold_core.user_filters.model import FilterSnapshot, SeamDirective, SeamDirectiveKind


def _panels():
    points = {f"{i}{j}": (float(i), float(j), 0.) for i in range(4) for j in range(2)}
    faces = [(f"{i}0", f"{i+1}0", f"{i+1}1", f"{i}1") for i in range(3)]
    source = _mesh("three panels", points, faces, (("10", "11"), ("20", "21")))
    context = run_pass_1_relations(run_pass_0(source))
    a, _ = context.relation_snapshot.patch_adjacencies.values()
    split = SeamDirective(a.chain_id, a.first_patch_id, a.second_patch_id, SeamDirectiveKind.SPLIT, "test")
    return replace(context, filter_snapshot=FilterSnapshot(directives=(split,)))


@pytest.mark.parametrize("structural_rows", [False, True])
def test_solving_the_compiled_tree_never_rebuilds_islands_or_cuts(structural_rows):
    context = _panels()
    expected = pins.run_skeleton_solve(context, structural_rows=structural_rows)
    assembly = islands.build_islands(context)
    quilt = islands.compile_quilt_topology(context.topology_snapshot, assembly)
    assert quilt.assembly is assembly
    assert len(quilt.stitched_chain_ids) == len(quilt.uv_cut_chain_ids) == len(quilt.uv_cut_source_edge_ids) == 1
    assert quilt.uv_cut_chain_ids == (context.filter_snapshot.directives[0].chain_id,)
    with pytest.raises(FrozenInstanceError):
        quilt.assembly = assembly
    with (patch.object(pins, "build_islands", side_effect=AssertionError),
          patch.object(pins, "compile_quilt_topology", side_effect=AssertionError),
          patch.object(islands, "uv_cut_chain_ids", side_effect=AssertionError)):
        result = pins.solve_quilt_topology(context, quilt, structural_rows=structural_rows)
    assert result == expected and result.constraints == expected.constraints
    assert result.assembly is assembly
    assert result.stitched_chain_ids is quilt.stitched_chain_ids
    assert result.uv_cut_chain_ids is quilt.uv_cut_chain_ids
    assert result.uv_cut_source_edge_ids is quilt.uv_cut_source_edge_ids


def test_the_local_entry_compiles_once_and_keeps_the_double_walk_of_a_slit():
    context = run_pass_1_relations(run_pass_0(make_quad_grid_with_inner_seam_source()))
    with (patch.object(pins, "build_islands", wraps=islands.build_islands) as build,
          patch.object(islands, "uv_cut_chain_ids", wraps=islands.uv_cut_chain_ids) as cuts):
        result = pins.run_skeleton_solve(context)
    build.assert_called_once_with(context)
    cuts.assert_called_once_with(context.topology_snapshot, result.assembly)
    assert not result.stitched_chain_ids
    assert result.uv_cut_chain_ids == ("chain:e1:e1",)
    assert result.uv_cut_source_edge_ids == {"e1"}
