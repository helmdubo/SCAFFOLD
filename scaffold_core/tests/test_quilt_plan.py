"""
Layer: tests

Rules:
- Run the real planners and solver on synthetic pass-3 inputs.
- Planning selects the tree and cuts once. Solving may neither rebuild nor replace them.
"""

from dataclasses import FrozenInstanceError, replace
import sys

import pytest

from scaffold_core.layer_4_features.model import FeatureOptions
from scaffold_core.layer_5_runtime import islands, pins, skeleton
from scaffold_core.pipeline import quilt_plan
from scaffold_core.pipeline.bevel_joins import plan_bevel_joins
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features, run_pass_3_filters
from scaffold_core.tests.test_bevel_joins import _corner, _curved_belt
from scaffold_core.tests.test_profile_rails import _ring
from scaffold_core.tests.test_slope_bands import _pitch
from scaffold_core.tests.test_wall_belts import _walls
from scaffold_core.user_filters.model import FilterOptions


@pytest.fixture
def calls():
    # Count the real calls even through previously imported aliases in subplanners.
    tracked = {f.__code__: f.__name__ for f in (
        islands.build_islands, islands.compile_quilt_topology, islands.uv_cut_chain_ids,
        pins.run_skeleton_solve, pins.solve_quilt_topology, skeleton.build_island_skeletons,
    )}
    events = []

    def record(frame, event, arg):
        if event == "call" and frame.f_code in tracked:
            events.append(tracked[frame.f_code])

    previous = sys.getprofile()
    try:
        sys.setprofile(record)
        yield events
    finally:
        sys.setprofile(previous)


PLANNED = ["build_islands", "compile_quilt_topology", "uv_cut_chain_ids"]
SOLVED = PLANNED + ["solve_quilt_topology", "build_island_skeletons"]


def _joined_corner():
    context, binding = _corner()
    return plan_bevel_joins(context, binding), binding


def _profile():
    base = run_pass_1_relations(run_pass_0(_ring()))
    features = run_pass_2_features(base, FeatureOptions(straighten_strips=True))
    return run_pass_3_filters(features, FilterOptions((0., 0., 1.))), None


@pytest.mark.parametrize("source, automatic, route", (
    (_joined_corner, True, "JOIN_BEVELS"),
    (_curved_belt, True, "BELT_CUT"),  # fixture already carries the bevel directives
    (_profile, True, "STRUCTURAL_BANDS"),
    (_profile, False, "PASS_3"),
    (lambda: (_walls(), None), True, "STRUCTURAL_BANDS"),
))
def test_plan_then_solve_reuses_the_only_assembly(source, automatic, route, calls, monkeypatch):
    context, binding = source()
    plan = quilt_plan.plan_quilts(context, binding, automatic=automatic)
    assert calls == PLANNED
    assert plan.route == route
    if plan.belt:
        assert len(set(plan.belt_islands)) == 2
        assert plan.belt.outer_cuts <= set(plan.topology.uv_cut_chain_ids)
    if source is _profile:
        assert len(plan.profiles.proposals) == (4 if automatic else 0)
    with pytest.raises(FrozenInstanceError):
        plan.topology = None

    def replan(*args, **kwargs):
        pytest.fail("A selected quilt must not reopen structural planning during placement")

    for name in ("plan_quilts", "plan_belt_cut", "plan_slope_bands", "plan_wall_belts",
                 "slope_axes", "wall_belt_islands", "plan_profile_rails"):
        monkeypatch.setattr(quilt_plan, name, replan)
    result, notes = quilt_plan.solve_quilts(plan, structural_rows=automatic)
    assert calls == SOLVED
    assert result.assembly is plan.topology.assembly
    assert result.uv_cut_chain_ids is plan.topology.uv_cut_chain_ids
    assert result.uv_cut_source_edge_ids is plan.topology.uv_cut_source_edge_ids
    assert result.stitched_chain_ids is plan.topology.stitched_chain_ids
    assert result.vertices
    if plan.profiles.proposals:
        assert all(s.profile_grid_pinned for s in result.constraints)
        assert sum(n.startswith("PROFILE_RAIL_RECTANGLE ") for n in notes) == 4


@pytest.mark.parametrize("substitute", (False, True))
def test_pitched_tree_is_checked_before_any_solve(calls, monkeypatch, substitute):
    context = _pitch()
    if not substitute:
        plan = quilt_plan.plan_quilts(context)
        assert calls == PLANNED
        band, = plan.slopes
        assert plan.topology.stitched_chain_ids == set(band.stitch_chain_ids)
        result, _ = quilt_plan.solve_quilts(plan, structural_rows=True)
        assert result.assembly is plan.topology.assembly
        assert calls == SOLVED
        return

    # Simulate a builder ignoring the internal cuts while respecting the
    # centre. Membership still agrees, but a transverse hinge wins the tie.
    _, (band,) = quilt_plan.plan_slope_bands(context)

    def transverse_tree(trial):
        filters = trial.filter_snapshot
        cuts = tuple(d for d in filters.directives if band.centre_patch_id in (d.first_patch_id, d.second_patch_id))
        tree = islands.build_islands(replace(trial, filter_snapshot=replace(filters, directives=cuts)))
        assert any(set(q.patch_ids) == set(band.patch_ids) for q in tree.islands)
        return tree

    monkeypatch.setattr(quilt_plan, "build_islands", transverse_tree)
    with pytest.raises(ValueError, match="^SLOPE_BAND_STITCH_MISMATCH$"):
        quilt_plan.plan_quilts(context)
    assert calls == PLANNED


@pytest.mark.parametrize("field", ("assembly", "stitched_chain_ids", "uv_cut_chain_ids", "uv_cut_source_edge_ids"))
def test_changed_topology_is_rejected_without_a_second_attempt(field, calls, monkeypatch):
    plan = quilt_plan.plan_quilts(*_joined_corner())
    assert calls == PLANNED
    original = getattr(plan.topology, field)
    assert original

    def drift(context, topology, *, structural_rows):
        assert topology is plan.topology
        solved = pins.solve_quilt_topology(context, topology, structural_rows=structural_rows)
        # Even a structurally equal second assembly breaks plan ownership.
        changed = replace(original) if field == "assembly" else type(original)()
        return replace(solved, **{field: changed})

    monkeypatch.setattr(quilt_plan, "solve_quilt_topology", drift)
    with pytest.raises(ValueError, match="^QUILT_TOPOLOGY_CHANGED$"):
        quilt_plan.solve_quilts(plan, structural_rows=True)
    assert calls == SOLVED
    assert getattr(plan.topology, field) is original


def test_reveal_cuts_are_verified_even_if_neither_side_is_on_the_outer_island():
    plan = quilt_plan.plan_quilts(_walls(reveal=True))
    assert len(plan.checked) == 1 and plan.checked.isdisjoint(plan.walls)
    assert len(next(i for i in plan.topology.assembly.islands if i.id in plan.checked).patch_ids) == 1


def test_a_wall_cannot_lose_its_skeleton_or_its_axis_proof(monkeypatch):
    plan = quilt_plan.plan_quilts(_walls())
    result = pins.solve_quilt_topology(plan.context, plan.topology)
    wall, = (s for s in result.skeletons if s.island_id in plan.walls)
    for frames in ((), (replace(wall, axis_a=replace(wall.axis_a, contradiction_by_run={"run": True})),)):
        monkeypatch.setattr(quilt_plan, "solve_quilt_topology", lambda *a, **kw: replace(result, skeletons=frames))
        with pytest.raises(ValueError, match="WALL_BELT_CONTRADICTION"):
            quilt_plan.solve_quilts(plan, structural_rows=False)
