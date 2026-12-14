"""
Layer: tests

Rules:
- Pipeline Pass 0 tests only.
- Tests may import Scaffold Core but must not define production logic.
"""

from __future__ import annotations

from dataclasses import replace

from scaffold_core.core.diagnostics import DiagnosticSeverity
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.capped_prism import make_capped_square_prism_all_seams_source
from scaffold_core.tests.fixtures.single_patch import make_single_quad_source


def test_pass_0_builds_topology_snapshot() -> None:
    context = run_pass_0(make_single_quad_source())

    assert context.source_snapshot is not None
    assert context.topology_snapshot is not None
    assert context.geometry_facts is not None
    assert len(context.topology_snapshot.patches) == 1
    assert len(context.topology_snapshot.chains) == 1
    assert len(context.topology_snapshot.patch_chains) == 1
    assert len(context.geometry_facts.patch_facts) == 1
    assert len(context.geometry_facts.chain_facts) == 1


def test_pass_0_single_quad_has_no_blocking_diagnostics() -> None:
    context = run_pass_0(make_single_quad_source())

    assert not [
        diagnostic
        for diagnostic in context.diagnostics.diagnostics
        if diagnostic.severity is DiagnosticSeverity.BLOCKING
    ]


def test_pass_0_closed_box_without_seams_blocks_uv_write() -> None:
    box = make_capped_square_prism_all_seams_source()
    assert not run_pass_0(box).diagnostics.has_blocking

    report = run_pass_0(replace(box, marks=())).diagnostics
    assert report.has_blocking
    blocking = [d for d in report.diagnostics if d.severity is DiagnosticSeverity.BLOCKING]
    assert [d.code for d in blocking] == ["TOPOLOGY_PATCH_OUTER_LOOP_COUNT"]
    assert blocking[0].evidence["outer_loop_count"] == 0


def test_passes_record_stage_timings_in_execution_order() -> None:
    context = run_pass_0(make_single_quad_source())

    assert [timing.name for timing in context.pass_timings] == [
        "pass_0.topology_snapshot",
        "pass_0.geometry_facts",
        "pass_0.validate_topology",
    ]
    assert all(timing.elapsed_seconds >= 0.0 for timing in context.pass_timings)

    relations_context = run_pass_1_relations(context)

    assert [timing.name for timing in relations_context.pass_timings] == [
        "pass_0.topology_snapshot",
        "pass_0.geometry_facts",
        "pass_0.validate_topology",
        "pass_1.relation_snapshot",
    ]
    assert all(timing.elapsed_seconds >= 0.0 for timing in relations_context.pass_timings)
