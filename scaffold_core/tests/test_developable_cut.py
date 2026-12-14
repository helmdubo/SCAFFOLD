"""
Layer: tests

Rules:
- The extra proof is local to an explicit wall cut.
- Check every face and seam of the developed belt, and preserve refusals.
"""

from dataclasses import replace
from itertools import combinations
import math

import pytest

from scaffold_core.layer_5_runtime import pins, strip_development
from scaffold_core.layer_5_runtime.islands import STITCH_FRAME_BARRIER, build_islands
from scaffold_core.pipeline import wall_cut
from scaffold_core.tests.fixtures.strip_patches import _mesh


def _tube(warp=0.):
    points, faces = {}, {}
    # Face IDs deliberately have no connection with geometric neighbours.
    for i, fid in enumerate((73, 9, 130, 88, 50, 1, 102, 44)):
        angle = i * math.pi / 4
        x, y = math.cos(angle), math.sin(angle)
        points[f"b{i}"] = (x, y, 0.)
        points[f"t{i}"] = (x + (warp if i == 2 else 0.), y, 3.)
        j = (i + 1) % 8
        faces[f"f{fid}"] = (f"t{i}", f"b{i}", f"b{j}", f"t{j}")
    return _mesh("quad_tube", points, faces, [(f"b{i}", f"t{i}") for i in (0, 1, 4, 5)])


def _local(source):
    base = wall_cut.run_pass_3_filters(wall_cut._structure(source), wall_cut.FilterOptions(world_up=(0, 0, 1)))
    loop = wall_cut._wall_cycle(base, "chain:e_b0_t0")
    context, _ = wall_cut._local_context(base, *loop)
    return context


@pytest.mark.parametrize("i", [0, 1, 4, 5])
def test_joins_the_two_planar_walls_across_curved_strips_only_for_the_requested_cut(i):
    source = _tube()
    local = _local(source)
    before = pins.run_skeleton_solve(local)
    assert len(before.assembly.islands) == 2
    assert any(d.reason == STITCH_FRAME_BARRIER for d in before.assembly.decisions)
    edge = f"e_b{i}_t{i}"
    plan = wall_cut.plan_wall_cut(source, [edge])
    result = plan.result
    assert len(result.assembly.islands) == 1 and result.skeletons[0].frame == "DEVELOPED_STRIP"
    assert result.uv_cut_source_edge_ids == {edge}
    assert result.stitched_chain_ids == plan.wall_chain_ids - {plan.chain_id}
    assert len(result.vertices) == 24 and result.residual_max < 1e-12
    for vertex in source.vertices:
        uv = {p.uv for p in result.vertices if p.source_vertex_id == vertex}
        assert len(uv) == (2 if vertex in source.edges[edge].vertex_ids else 1)
    points = {(p.patch_id, p.source_vertex_id): p.uv for p in result.vertices}
    for fid, face in source.faces.items():
        patch = result.patch_by_source_face[fid]
        for a, b in combinations(face.vertex_ids, 2):
            distance = math.dist(source.vertices[a].position, source.vertices[b].position)
            assert math.dist(points[patch, a], points[patch, b]) == pytest.approx(distance, abs=1e-12)
    assert pins.run_skeleton_solve(local) == before
    assert source == _tube()


def _subdivided():
    source = _tube()
    points = {k: v.position for k, v in source.vertices.items()}
    faces = {k: v.vertex_ids for k, v in source.faces.items()}
    a, b, c, d = faces.pop("f130")
    for key, i, j in (("u", a, d), ("v", b, c)):
        x, y, z = (0.5 * (p + q) for p, q in zip(points[i], points[j]))
        points[key] = (x, y, z + (0.001 if key == "u" else 0))
    faces["f130"] = (a, b, "v", "u")
    faces["f203"] = ("u", "v", c, d)
    return _mesh("subdivided", points, faces, [source.edges[m.target_id].vertex_ids for m in source.marks])


def test_preserves_the_corner_inside_a_nearly_straight_directional_run():
    plan = wall_cut.plan_wall_cut(_subdivided(), ["e_b0_t0"])
    sites = {s.source_vertex_id: s for run in plan.result.constraints[0].runs for s in run.stations}
    assert sites["u"].fraction == pytest.approx(0.5)
    assert abs(sites["u"].bridge_offset[1]) == pytest.approx(.001)
    points = {p.source_vertex_id: p.uv for p in plan.result.vertices}
    assert math.dist(points["u"], points["v"]) == pytest.approx(3.001)


def test_a_twisted_quad_keeps_the_original_refusal_even_if_one_diagonal_unfolds():
    source = _tube(warp=.03)
    context = _local(source)
    assert pins.run_skeleton_solve(context, developable_cut="chain:e_b0_t0") == pins.run_skeleton_solve(context)
    with pytest.raises(ValueError, match="WALL_CUT_STITCH_REFUSED"):
        wall_cut.plan_wall_cut(source, ["e_b0_t0"])


def test_the_frame_proof_cannot_override_other_g5_decisions():
    context = _local(_tube())
    assembly = build_islands(context)
    assert strip_development.develop_strip(context, assembly, "chain:e_b1_t1") is None
    for reason in ("rigid overlap", "split by a user filter: roof", "non-tree seam stays cut"):
        decisions = tuple(replace(d, accepted=False, reason=reason) if d.accepted else d for d in assembly.decisions)
        changed = replace(assembly, decisions=decisions)
        assert strip_development.develop_strip(context, changed, "chain:e_b0_t0") is None


def _fluted():
    points, faces = {}, {}
    n = 128
    for i in range(n):
        angle = i * 2 * math.pi / n
        r = .075 if i % 2 else .01
        x, y = r * math.cos(angle), r * math.sin(angle)
        points[f"b{i}"] = (x, y, 1.)
        points[f"t{i}"] = (4*x, 4*y, 4.)
        j = (i + 1) % n
        faces[f"f{7*i%n}"] = (f"t{i}", f"b{i}", f"b{j}", f"t{j}")
    return _mesh("fluted", points, faces, [(f"b{i}", f"t{i}") for i in (0, 1, n//2, n//2 + 1)])


def test_a_fluted_cone_winds_more_than_once_and_overlaps_nonadjacent_faces(monkeypatch):
    # The panels are truly planar. The sum of sector angles exceeds 2*pi.
    measured = []
    original = strip_development.measure_uv_quality

    def record(rows):
        quality = original(rows)
        measured.append(quality[0])
        return quality

    monkeypatch.setattr(strip_development, "measure_uv_quality", record)
    with pytest.raises(ValueError, match="WALL_CUT_STITCH_REFUSED"):
        wall_cut.plan_wall_cut(_fluted(), ["e_b0_t0"])
    assert measured[0].overlaps > 0
    assert measured[0].stretch_max < 1 + 1e-12


def test_final_certification_detects_a_lost_station_or_moved_pin():
    context = _local(_subdivided())
    cut = "chain:e_b0_t0"
    result = pins.run_skeleton_solve(context, developable_cut=cut)
    _, chart = strip_development.develop_strip(context, build_islands(context), cut)
    assert strip_development.certified_pins(context, result, chart, cut)
    missing = tuple(p for p in result.vertices if p.source_vertex_id != "u")
    assert not strip_development.certified_pins(context, replace(result, vertices=missing), chart, cut)
    moved = tuple(replace(p, uv=(0., 1.)) if p.source_vertex_id == "u" else p for p in result.vertices)
    assert not strip_development.certified_pins(context, replace(result, vertices=moved), chart, cut)
