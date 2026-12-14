"""
Layer: tests

Rules:
- The optional Conformal transfer can only release pins on the requested quilts.
- Use the normal solve and a synthetic stitched sheet plus a detached face.
"""

from dataclasses import replace

import pytest

from scaffold_core.layer_5_runtime.pins import retain_quilt_spines, run_skeleton_solve
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.run_corner_sheets import _sheet


def _solve():
    points = {
        "a": (0., 0., 0.), "b": (2., 0., 0.), "c": (4., 0., 0.),
        "d": (0., 1., 0.), "e": (2., 1., 0.), "f": (4., 1., 0.),
        "g": (7., 0., 0.), "h": (8., 0., 0.), "i": (8., 2., 0.), "j": (7., 2., 0.),
    }
    faces = {"left": tuple("abed"), "right": tuple("bcfe"), "extra": tuple("ghij")}
    mesh = _sheet("sides", points, faces, (("b", "e"),))
    return run_skeleton_solve(run_pass_1_relations(run_pass_0(mesh)))


def test_transfer_keeps_longest_line_both_seam_occurrences_and_other_quilt():
    original = _solve()
    target = next(p.island_id for p in original.vertices if p.source_vertex_id == "a")
    ids = frozenset({target})
    transfer = retain_quilt_spines(original, ids)
    retained = [p for p in transfer.vertices if p.island_id == target]
    assert sorted(p.source_vertex_id for p in retained) in [list("abbc"), list("deef")]
    assert len({p.uv for p in retained}) == 3
    assert transfer.vertices == tuple(p for p in original.vertices if p.island_id != target or p in retained)
    assert replace(transfer, vertices=original.vertices, diagnostics=original.diagnostics) == original == _solve()
    assert transfer.diagnostics[:-1] == original.diagnostics
    assert transfer.diagnostics[-1].startswith(f"BEVEL_JOIN_RETAINED_SPINE {target} ")
    reversed_input = replace(original, vertices=original.vertices[::-1])
    assert retain_quilt_spines(reversed_input, ids).vertices == transfer.vertices[::-1]
    with pytest.raises(ValueError, match="BEVEL_JOIN_NO_SPINE"):
        retain_quilt_spines(transfer, ids)


def test_unrelated_pins_on_the_same_axis_are_not_added_to_the_line():
    original = _solve()
    extras = tuple(replace(p, vertex_id="extra-" + p.vertex_id, uv=(100., p.uv[1])) for p in original.vertices)
    ids = frozenset(s.island_id for s in original.skeletons)
    transfer = retain_quilt_spines(replace(original, vertices=original.vertices + extras), ids)
    assert transfer.vertices == retain_quilt_spines(original, ids).vertices
    assert len(transfer.diagnostics) == len(original.diagnostics) + 2


@pytest.mark.parametrize("change", [
    {"frame": "LADDER"}, {"quilt_ladder_by_patch": {"patch": "held"}}, {"node_frame_mismatches": ("node",)},
    {"rail_frame_conflicts": ("rail",)}, {"line_by_run": {}},
])
def test_unavailable_spine_fails_the_whole_transfer(change):
    result = _solve()
    first, last = result.skeletons
    result = replace(result, skeletons=(first, replace(last, **change)))
    with pytest.raises(ValueError, match="BEVEL_JOIN_NO_SPINE"):
        retain_quilt_spines(result, frozenset({first.island_id, last.island_id}))


def test_no_request_missing_island_and_collapsed_line_are_refused():
    result = _solve()
    collapsed = replace(result, vertices=tuple(replace(p, uv=(0., 0.)) for p in result.vertices))
    for request in (frozenset(), frozenset({"absent"}), frozenset({result.skeletons[0].island_id})):
        with pytest.raises(ValueError, match="BEVEL_JOIN_NO_SPINE"):
            retain_quilt_spines(collapsed, request)
