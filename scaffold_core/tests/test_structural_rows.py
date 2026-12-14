"""
Layer: tests

Rules:
- Exercise the opt-in row constraint through the normal island solve.
- Check occurrence, frame, station and rejection invariants on synthetic inputs.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from scaffold_core.layer_5_runtime import axis_solve
from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
from scaffold_core.layer_5_runtime.structural_rows import _polygon_issue, _sites, _validate_move
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.run_corner_sheets import _sheet, make_folded_sheet_source


def _notch(*, stitched=False, reverse=False, seams=(), bend=0.0, warp=0.0, skew=0.0015):
    # e-f-g-h is the straight side of a lintel. f-g is the axis run, e and
    # h are stations, e-f and g-h are internal edges over the two legs.
    points = {
        "a": (0., 0., 0.), "b": (1., -skew, 0.), "c": (3., 0., 0.), "d": (4., 0., 0.),
        "e": (0., 2. - bend, 0.), "f": (1., 2., 0.), "g": (3., 2., 0.), "h": (4., 2. - bend, 0.),
        "i": (0., 3., warp), "j": (4., 3., 0.),
    }
    faces = {"bridge": tuple("efghji"), "left": tuple("abfe"), "right": tuple("cdhg")}
    if stitched:
        points.update(k=(-1., 0., 0.), l=(-1., 3., 0.))
        faces["side"] = tuple("kaeil")
        seams = (("a", "e"), ("e", "i"))
    if reverse:
        faces = {fid: loop[::-1] for fid, loop in faces.items()}
    return run_pass_1_relations(run_pass_0(_sheet("notch", points, faces, seams)))


@pytest.mark.parametrize("stitched,reverse", [(False, False), (False, True), (True, False)])
def test_existing_run_aligns_both_stations_with_original_fractions_and_frame_gauge(stitched, reverse):
    context = _notch(stitched=stitched, reverse=reverse)
    before = run_skeleton_solve(context)
    assert before == run_skeleton_solve(context, structural_rows=False)
    assert not before.row_diagnostics
    after = run_skeleton_solve(context, structural_rows=True)
    index, name = (0, "AXIS_A") if stitched else (1, "AXIS_B")
    assert after.row_diagnostics == (f"ROW_ALIGNED island:0 bridge {name} edge:e_f_g",)
    old = {p.source_vertex_id: p.uv[index] for p in before.vertices}
    new = {p.source_vertex_id: p.uv[index] for p in after.vertices}
    assert abs(old["e"] - old["f"]) > 0.0005
    assert [new[v] for v in "efgh"] == pytest.approx([new["f"]] * 4, abs=1e-10)
    assert new["e"] == pytest.approx((new["a"] + 2 * new["i"]) / 3)
    assert new["h"] == pytest.approx((new["d"] + 2 * new["j"]) / 3)
    seam = [p for p in after.vertices if p.source_vertex_id == "e"]
    if stitched:
        assert len(seam) == 2 and seam[0].patch_id != seam[1].patch_id
        assert seam[0].uv == pytest.approx(seam[1].uv)
    assert after.assembly == before.assembly
    assert after.uv_cut_source_edge_ids == before.uv_cut_source_edge_ids
    assert after.stitched_chain_ids == before.stitched_chain_ids
    assert not after.axis_parallel_violations and not after.node_frame_mismatches
    assert not after.seam_length_mismatches and not after.rail_frame_conflicts
    a, b = before.skeletons[0], after.skeletons[0]
    assert a.node_by_run_end == b.node_by_run_end
    assert a.orientation_by_run == b.orientation_by_run
    for x, y in ((a.axis_a, b.axis_a), (a.axis_b, b.axis_b)):
        assert x.equation_count == y.equation_count
        assert x.coordinate_by_node.keys() == y.coordinate_by_node.keys()
        assert sum(x.coordinate_by_node.values()) == pytest.approx(sum(y.coordinate_by_node.values()), abs=1e-10)


@pytest.mark.parametrize("options", [{"bend": 0.002}, {"seams": (("e", "f"), ("g", "h"))}, None])
def test_no_row_for_a_bend_patch_boundary_or_unframed_sheet(options):
    context = _notch(**options) if options else run_pass_1_relations(run_pass_0(make_folded_sheet_source()))
    assert run_skeleton_solve(context) == run_skeleton_solve(context, structural_rows=True)


@pytest.mark.parametrize("options,code", [
    ({"warp": 0.0005}, "ROW_SKIPPED_NONPLANAR"), ({"skew": 0.000001}, "ROW_ALREADY_ALIGNED"),
])
def test_bypassed_rows_leave_the_entire_result_unchanged(options, code):
    context = _notch(**options)
    after = run_skeleton_solve(context, structural_rows=True)
    assert after.row_diagnostics == (f"{code} island:0 bridge AXIS_B edge:e_f_g",)
    assert replace(after, row_diagnostics=()) == run_skeleton_solve(context)


def test_dense_system_has_a_hard_bound(monkeypatch):
    monkeypatch.setattr(axis_solve, "MAX_ROW_CONSTRAINTS", 2)
    context = _notch()
    after = run_skeleton_solve(context, structural_rows=True)
    assert after.row_diagnostics[0].startswith("ROW_SKIPPED_LIMIT ")
    assert after.skeletons == run_skeleton_solve(context).skeletons


def test_ambiguous_occurrences_lock_every_possible_support():
    axis = SimpleNamespace(coordinate_by_node=dict.fromkeys("abcdef", 0.))
    ends = {(1, "END"): "a", (2, "END"): "b"}
    sk = SimpleNamespace(axis_a=axis, axis_b=axis, vertex_by_run_end=dict.fromkeys(ends, "v"), node_by_run_end=ends)
    lookups = SimpleNamespace(evidence_by_id=dict.fromkeys((1, 2), SimpleNamespace(patch_id="p")))
    sites, locked = _sites(sk, lookups, [
        (("w", "p"), "s", "c", "d", 0.25), (("w", "p"), "s", "e", "f", 0.25),
    ])
    assert not sites and locked == set("abcdef")


def _axis(edges, frame):
    runs = [SimpleNamespace(id=i, length=length) for i, (_, _, length, _) in enumerate(edges)]
    roles = {i: role for i, (_, _, _, role) in enumerate(edges)}
    signs = {i: 1. for i in roles}
    ends = {(i, end): node for i, (a, b, _, _) in enumerate(edges) for end, node in (("START", a), ("END", b))}
    solve = axis_solve.solve_axis("AXIS_A", runs, roles, signs, ends, [], 0.001, frame_coordinate_by_node=frame)
    return solve, runs, roles, signs, ends, frame, 0.001


def test_frame_drift_checked_on_indirectly_moved_component_members():
    frame = {"base": -1., "a": 0., "b": 0., "p": -0.0009, "q": -0.0016}
    args = _axis([
        ("base", "a", 1., "AXIS_A"), ("base", "b", 1.001, "AXIS_A"),
        ("a", "p", 0.2, "AXIS_B"), ("p", "q", 0.2, "AXIS_B"),
    ], frame)
    assert max(abs(v - frame[n]) for n, v in args[0].coordinate_by_node.items()) < 0.001
    result, reason = axis_solve.align_axis_rows(*args, [({"a": 1.}, {"b": 1.})], set())
    assert reason == "FRAME_DRIFT" and result is args[0]


def test_joint_distance_to_frame_checked_even_if_both_axis_errors_are_in_budget():
    old = SimpleNamespace(axis="AXIS_A", coordinate_by_node={"a": 0.})
    new = SimpleNamespace(axis="AXIS_A", coordinate_by_node={"a": 0.0008})
    other = SimpleNamespace(axis="AXIS_B", coordinate_by_node={"a": 0.0008})
    frame = {"AXIS_A": {"a": 0.}, "AXIS_B": {"a": 0.}}
    before = SimpleNamespace(axis_a=old, axis_b=other)
    after = SimpleNamespace(axis_a=new, axis_b=other)
    assert _validate_move(before, after, frame, 0.001, []) == "FRAME_DRIFT"


def test_locked_group_does_not_veto_a_separate_gauge():
    frame = {"base": -1., "root": -1., "a": 0., "b": 0., "c": 0., "d": 0.}
    args = _axis([
        ("base", "a", 0.9998, "AXIS_A"), ("base", "b", 1.0002, "AXIS_A"),
        ("root", "c", 0.9998, "AXIS_A"), ("root", "d", 1.0002, "AXIS_A"),
    ], frame)
    solve, runs, roles, signs, ends, _, _ = args
    sk = SimpleNamespace(axis_role_by_run=roles, orientation_by_run=signs, node_by_run_end=ends)
    rows = [("1", [({"a": 1.}, {"b": 1.})]), ("2", [({"c": 1.}, {"d": 1.})])]
    first, second = axis_solve.row_groups(sk, runs, "AXIS_A", rows)
    good, reason = axis_solve.align_axis_rows(*args, first[0][1], {"c", "d"})
    assert not reason and good.coordinate_by_node["a"] == pytest.approx(good.coordinate_by_node["b"])
    assert good.coordinate_by_node["c"] == solve.coordinate_by_node["c"]
    kept, reason = axis_solve.align_axis_rows(good, *args[1:], second[0][1], {"c", "d"})
    assert reason == "INCOMPATIBLE" and kept is good


@pytest.mark.parametrize("end,reason", [
    ([(0, 0), (3, 0), (3, 2), (4, 1)], "INTERSECTION"),
    ([(0, 0), (3, 0), (2, 0), (0, 2)], "COLLAPSE"),
    ([(0, 0), (3, 0), (1, 1), (0, 2)], "CORNER"),
    ([(0, 0), (0, 2), (3, 2), (3, 0)], "FLIP"),
    ([(0, 0), (1, 0), (3, 0), (0, 2)], None),
])
def test_polygon_guards_allow_straightening_but_reject_crossings_and_turnovers(end, reason):
    assert _polygon_issue([(0, 0), (3, 0), (3, 2), (0, 2)], end) == reason
