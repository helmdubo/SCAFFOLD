"""
Layer: tests

Rules:
- Aggregate oriented boundary uses and prove shared support before grouping.
- Preserve source facts, distinguish observed rows from automatic UV edits.
"""

from collections import Counter
from dataclasses import replace
from math import cos, sin

from scaffold_core.pipeline.inspection import inspect_chain_structure, inspect_pipeline_context, inspect_semantics
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_3_filters
from scaffold_core.tests.fixtures.quad_ladders import _mesh
from scaffold_core.tests.test_bevel_belt_loops import _cube
from scaffold_core.tests.test_surface_paths import _wall
from scaffold_core.user_filters.model import FilterOptions


def _groups(context, binding=None):
    graph = inspect_chain_structure(context, binding)
    relations, traits, groups = inspect_semantics(context, graph, binding)
    assert set(relations) == set(context.topology_snapshot.patch_chains)
    assert set(traits) == set(context.topology_snapshot.patches)
    assert all(len(g.members) == len(set(g.members)) > 1 and set(g.members) <= relations.keys() for g in groups)
    return groups


def _facades(n=1, stagger=False):
    positions, faces = {}, []
    holes = {(1, 1), (3, 1), (1, 3), (3, 3)}
    for i in range(n):
        def v(x, y):
            return f"{i}:{x}:{y}"

        for x in range(6):
            for y in range(6):
                positions[v(x, y)] = (x + i * 6, 0., y + (.25 if stagger and x >= 3 else 0.))
                if x < 5 and y < 5 and (x, y) not in holes:
                    faces.append((v(x, y), v(x+1, y), v(x+1, y+1), v(x, y+1)))
    return run_pass_1_relations(run_pass_0(_mesh("facades", positions, faces)))


def test_rows_require_a_shared_panel_and_matching_levels():
    context = _facades(2)
    assert not _groups(context)
    ctx = run_pass_3_filters(context, FilterOptions((0., 0., 1.)))
    groups = _groups(ctx)
    assert Counter(g.kind for g in groups) == {"OPENING_ROW": 4, "STACKED_ROWS": 2}
    graph = inspect_pipeline_context(ctx, "structure")["structure"]
    assert len(graph["compounds"]) == 6
    for group in groups:
        assert len({graph["uses"][k]["patch"] for k in group.members}) == 1
        assert all(graph["uses"][k]["relations"]["outer_loops"] for k in group.members)
    assert all("PLANAR_WITH_OPENINGS" in p["traits"]["tags"] for p in graph["patches"].values())
    assert not _groups(run_pass_3_filters(_facades(stagger=True), FilterOptions((0., 0., 1.))))


def test_levels_survive_rotation_of_the_input_and_its_axis():
    source = _facades().source_snapshot
    c, s = cos(.1), sin(.1)
    vertices = {k: replace(v, position=(x*c + z*s, y, z*c - x*s))
                for k, v in source.vertices.items() for x, y, z in (v.position,)}
    ctx = run_pass_1_relations(run_pass_0(replace(source, vertices=vertices)))
    groups = _groups(run_pass_3_filters(ctx, FilterOptions((s, 0., c))))
    assert Counter(g.kind for g in groups) == {"OPENING_ROW": 2, "STACKED_ROWS": 1}


def test_wall_and_bevel_systems_keep_all_patch_occurrences_and_require_an_up_for_wall_role():
    plain = _wall()
    walls = run_pass_3_filters(plain, FilterOptions((0., 0., 1.)))
    panel, = _groups(plain)
    wall, = _groups(walls)
    assert panel.kind == "PANEL_RUN" and wall.kind == "WALL_RUN"
    assert panel.members == wall.members and len(wall.members) == 12
    ctx, binding = _cube()
    groups = _groups(run_pass_3_filters(ctx, FilterOptions((0., 0., 1.))), binding)
    assert Counter(g.kind for g in groups)["BEVEL_TRANSITION"] == 3


def test_stacked_belts_require_a_full_twin_rail():
    points = [(0., 0.), (1., 0.), (1., 1.), (0., 1.)]
    positions = {f"v{i}{z}": (x, y, z) for i, (x, y) in enumerate(points) for z in range(3)}
    faces = [(f"v{i}{j}", f"v{(i+1)%4}{j}", f"v{(i+1)%4}{j+1}", f"v{i}{j+1}")
             for i in range(4) for j in range(2)]
    seams = [(f"v{i}{j}", f"v{i}{j+1}") for i in range(4) for j in range(2)]
    seams += [(f"v{i}1", f"v{(i+1)%4}1") for i in range(4)]
    ctx = run_pass_1_relations(run_pass_0(_mesh("bands", positions, faces, seams)))
    groups = _groups(run_pass_3_filters(ctx, FilterOptions((0., 0., 1.))))
    # The four upright two-panel runs coexist with two transverse belts.
    assert Counter(g.kind for g in groups) == {"WALL_BELT": 2, "STACKED_BELTS": 1, "WALL_RUN": 4}
    rails = [set(g.members) for g in groups if g.kind == "WALL_BELT"]
    stack, = (g for g in groups if g.kind == "STACKED_BELTS")
    assert len(stack.members) == 32 and set(stack.members) == rails[0] | rails[1]
