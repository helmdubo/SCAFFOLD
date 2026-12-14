"""
Layer: tests

Rules:
- Exercise the loop triangle quality check on plain data, without Blender.
"""

from math import inf, nan, sqrt
from types import SimpleNamespace

import pytest

from scaffold_core.layer_5_runtime import quilt_fill, uv_quality, uv_transfer
from scaffold_core.layer_5_runtime.uv_quality import measure_uv_quality
from scaffold_core.layer_5_runtime.uv_transfer import check_wall_uvs, measure_quilt_uvs

XYZ = ((0., 0., 0.), (1., 0., 0.), (0., 1., 0.))
UV = ((0., 0.), (1., 0.), (0., 1.))


def test_contact_is_allowed_and_islands_can_stack():
    rows = [
        ("a", 1, XYZ, UV),
        ("a", 2, XYZ, ((1., 0.), (1., 1.), (0., 1.))),
        ("a", 3, XYZ, ((1., 1.), (2., 1.), (1., 2.))),
        ("b", 4, XYZ, UV),
    ]
    report = measure_uv_quality(iter(rows))
    assert report == measure_uv_quality(reversed(rows))
    assert report["a"].triangle_count == 3 and report["b"].triangle_count == 1
    assert all(q.valid and q.overlaps == 0 for q in report.values())
    assert measure_uv_quality([]) == {}


@pytest.mark.parametrize("scale", [1e-12, 1., 1e12])
def test_containment_mirror_and_fold_within_the_same_ngon(scale):
    def scaled(points):
        return tuple(((u + 5) * scale, (v - 7) * scale) for u, v in points)

    rows = [
        (1, "ngon", XYZ, scaled(UV)),
        (1, "ngon", XYZ, scaled(((0., 1.), (1., 0.), (.2, .2)))),
        (1, "inner", XYZ, scaled(((.3, .3), (.4, .3), (.3, .4)))),
        (1, "other", XYZ, scaled(((2., 0.), (3., 0.), (2., 1.)))),
        (2, "mirror", XYZ, scaled((UV[0], UV[2], UV[1]))),
    ]
    q, mirrored = measure_uv_quality(rows).values()
    assert (q.flipped, q.overlaps, q.collapsed) == (1, 3, 0)
    assert q.invalid_faces == {"ngon", "inner"} and not q.valid
    assert mirrored.flipped == 1 and not mirrored.valid
    assert mirrored.stretch_max == pytest.approx(1.)


def test_crossing_without_any_contained_vertex_and_coincident_triangles():
    up = ((-2., -1.), (2., -1.), (0., 2.))
    down = ((2., 1.), (-2., 1.), (0., -2.))
    rows = [(0, 1, XYZ, up), (0, 2, XYZ, down), (0, 3, XYZ, up)]
    q = measure_uv_quality(rows)[0]
    assert q.overlaps == 3 and q.invalid_faces == {1, 2, 3}


def test_thin_neighbours_agree_on_a_long_shared_diagonal():
    a, b = (0., 0.), (9., 11.)
    rows = [
        (0, 0, XYZ, ((-14 * 1e-6, -81 * 1e-6), b, a)),
        (0, 1, XYZ, ((-38 * 1e-6, -5 * 1e-6), a, b)),
    ]
    assert measure_uv_quality(rows)[0].valid


def test_new_collapse_is_distinct_from_an_originally_flat_triangle():
    line = ((0., 0.), (1., 0.), (2., 0.))
    original = ((0., 0., 0.), (1., 0., 0.), (2., 0., 0.))
    report = measure_uv_quality([(0, 0, original, line), (1, 1, XYZ, line), (1, 2, XYZ, (UV[0],) * 3)])
    assert report[0].valid and report[0].source_degenerate == 1
    assert report[0].collapsed == report[0].stretch_max == 0
    assert report[1].collapsed == 2 and report[1].invalid_faces == {1, 2}


def test_singular_value_ratio_in_a_rotated_source_frame_and_under_shear():
    xyz = ((2., 1., 3.), (2., 4., 7.), (2., 3., 14.))  # local edges (5, 0) and (10, 5)
    uv = ((0., 0.), (0., 1.), (-1., 2.))
    shear = ((0., 0.), (1., 0.), (1., 1.))
    q = measure_uv_quality([(0, 0, xyz, uv), (1, 1, XYZ, shear)])
    assert q[0].stretch_max == pytest.approx(1.)
    assert q[1].stretch_max == pytest.approx((3 + sqrt(5)) / 2)


@pytest.mark.parametrize("bad", [nan, inf, -inf])
def test_nonfinite_coordinates_are_rejected_with_the_face_id(bad):
    for xyz, uv in [(((bad, 0., 0.), *XYZ[1:]), UV), (XYZ, ((bad, 0.), *UV[1:]))]:
        with pytest.raises(ValueError, match="f21"):
            measure_uv_quality([(0, "f21", xyz, uv)])


@pytest.mark.parametrize("axis", [0, 1])
def test_a_strip_of_disjoint_triangles_skips_sat_and_keeps_stretch_tail(monkeypatch, axis):
    monkeypatch.setattr(uv_quality, "_triangles_overlap", lambda *_: pytest.fail("disjoint boxes"))
    rows = []
    for i in range(100):
        a, b = (200 * i, 0) if axis == 0 else (0, 200 * i)
        rows.append((0, i, XYZ, ((a, b), (a + i + 1, b), (a, b + 1))))
    q = measure_uv_quality(rows)[0]
    assert q.valid and q.stretch_p95 == pytest.approx(96.) and q.stretch_max == pytest.approx(100.)


def test_wall_readback_allows_only_a_strict_subset_of_existing_local_conflicts():
    def sample(groups):
        return measure_uv_quality([
            (0, i, XYZ, [(x + offset, y) for x, y in UV]) for i, offset in enumerate(groups)
        ], track_pairs=True)[0]

    old = sample([0, 0, 0, 3])
    fewer = sample([0, 0, 2, 3])
    assert not fewer.valid and fewer.improves_wall([old])
    assert not old.improves_wall([old])
    assert not sample([0, 1, 2, 2]).improves_wall([old])
    assert not sample([0, 1]).improves_wall([old])
    assert not measure_uv_quality([(0, 1, XYZ, UV[::-1])])[0].improves_wall([sample([0])])


def test_wall_refinement_cannot_inherit_cross_patch_overlaps():
    # Three coincident triangles on A, one on B. The surviving contact
    # includes B and must fail despite reducing the number of overlaps.
    raw = measure_uv_quality([("A" if i < 3 else "B", i, XYZ, UV) for i in range(4)], track_pairs=True)
    final = measure_uv_quality([
        ("Q", i, XYZ, tuple((x + offset, y) for x, y in UV))
        for i, offset in enumerate((0, 1, 2, 0))
    ], track_pairs=True)["Q"]
    assert final.overlaps == 1 and not final.improves_wall(raw.values())


def _wall_stage(monkeypatch, mesh, solve):
    # Rotate the first face's Edit Mode loop origin. Blender may number
    # the loops differently after the transition back to Object Mode.
    class Loop:
        def __init__(self, index):
            self.vert = SimpleNamespace(index=mesh.loops[index].vertex_index)
            self.uv = mesh.uv_layers.active.uv[index].vector

        def __getitem__(self, key):
            return self

    class Vertices(list):
        def index_update(self):
            pass

    obj = SimpleNamespace
    bm = obj(verts=Vertices(mesh.vertices), loops=obj(layers=obj(uv=obj(active=mesh.uv_layers.active))),
             faces=[obj(index=i, loops=[Loop(k) for k in ids])
                    for i, ids in enumerate(((1, 2, 3, 0), (4, 5, 6)))],
             calc_loop_triangles=lambda: ())

    def refine(result, faces, xyz, triangles, uv, layout, **kwargs):
        moved = {f: tuple((x + 2., y) for x, y in points) for f, points in uv.items()}
        return moved, {}, {}

    monkeypatch.setattr(quilt_fill, "refine_quilts", refine)
    info = {}
    uv_transfer._apply_layout(bm, solve, None, constrained=True, strip_rows=False, summary=info, wall_islands={"Q"})
    for item in mesh.uv_layers.active.uv:
        item.vector = (item.vector[0] + 2., item.vector[1])
    return info


def test_wall_readback_uses_one_fill_and_one_object_mode_tessellation(monkeypatch):
    mesh, solve, _, _ = _stage()
    info = _wall_stage(monkeypatch, mesh, solve)
    samples = []

    def record(rows, **kwargs):
        samples.append(list(rows))
        return measure_uv_quality(samples[-1], **kwargs)

    monkeypatch.setattr(uv_transfer, "measure_uv_quality", record)
    assert check_wall_uvs(mesh, solve, {"Q"}, info) == ["WALL_BELT_VERIFIED Q remaining face pairs 0"]
    final, raw = samples
    assert [k for k, *_ in raw] == ["A", "A", "B"]
    assert [k for k, *_ in final] == ["Q"] * 3
    for before, after in zip(raw, final, strict=True):
        assert before[1:3] == after[1:3]
        assert before[3] == tuple(p[:2] for p in before[2])
        assert after[3] == tuple((x + 2., y) for x, y in before[3])
    with pytest.raises(ValueError, match="WALL_BELT_MISSING_FILL"):
        check_wall_uvs(mesh, solve, {"Q"}, info)


@pytest.mark.parametrize("failure", ["broken", "layer", "scope", "solve"])
def test_wall_readback_rejects_broken_stitch_or_foreign_capture(monkeypatch, failure):
    mesh, solve, uv, _ = _stage()
    info = _wall_stage(monkeypatch, mesh, solve)
    error = "WALL_BELT_MISSING_FILL"
    if failure == "broken":
        uv[4].vector = (3., 3.)
        error = "BEVEL_JOIN_BROKEN_EDGE"
    elif failure == "layer":
        mesh.uv_layers.active.name = "Other"
    elif failure == "scope":
        del info["_wall_fill"][2]["f0"]
        error = "WALL_BELT_FILL_SCOPE"
    else:
        solve = SimpleNamespace(**vars(solve))
    with pytest.raises(ValueError, match=error):
        check_wall_uvs(mesh, solve, {"Q"}, info)


def test_combined_stretch_uses_all_triangles_instead_of_the_worse_island_percentile():
    rows = [(int(i == 99), i, XYZ, ((200 * i, 0), (201 * i + 1, 0), (200 * i, 1))) for i in range(100)]
    large, small = measure_uv_quality(rows).values()
    whole = measure_uv_quality((0, *row[1:]) for row in rows)[0]
    assert small.stretch_p95 == 100 and large.stretch_p95 == 95
    assert large.combined_stretch_p95(small) == small.combined_stretch_p95(large) == whole.stretch_p95 == 96
    assert large.stretches == tuple(range(1, 100))


def test_combined_stretch_rejects_empty_and_partial_samples():
    flat = (UV[0],) * 3
    whole, empty, partial = measure_uv_quality([
        (0, 0, XYZ, UV), (1, 1, XYZ, flat), (2, 2, XYZ, UV), (2, 3, XYZ, flat),
    ]).values()
    for incomplete in (empty, partial):
        with pytest.raises(ValueError, match="INCOMPLETE_STRETCH_SAMPLES"):
            whole.combined_stretch_p95(incomplete)


def _stage():
    # Quad joined to a triangle at e1. The quad tessellates along 1-3, not 0-2.
    obj = SimpleNamespace
    points = [(0., 0.), (1., 0.), (1., 1.), (0., 1.), (2., 0.)]
    loops = [obj(vertex_index=v, edge_index=e) for v, e in [(0, 0), (1, 1), (2, 2), (3, 3), (2, 1), (1, 4), (4, 5)]]
    uv = [obj(vector=points[loop.vertex_index]) for loop in loops]
    triangles = [obj(polygon_index=p, loops=t) for p, t in [(0, (0, 1, 3)), (0, (1, 2, 3)), (1, (4, 5, 6))]]
    mesh = obj(
        is_editmode=False, vertices=[obj(co=(*p, 0.)) for p in points], loops=loops,
        polygons=[obj(index=0, loop_indices=range(4)), obj(index=1, loop_indices=range(4, 7))],
        uv_layers=obj(active=obj(uv=uv, name="Scaffold")), calc_loop_triangles=lambda: setattr(mesh, "loop_triangles", triangles),
    )
    solve = obj(
        patch_by_source_face={"f0": "A", "f1": "B"}, uv_cut_source_edge_ids=frozenset(),
        assembly=obj(island_by_patch_id={"A": "Q", "B": "Q"}),
    )
    return mesh, solve, uv, triangles


@pytest.mark.parametrize("loop", [4, 5])
def test_readback_checks_both_ends_of_a_sewn_edge(loop):
    mesh, result, uv, _ = _stage()
    q = measure_quilt_uvs(mesh, result, {"Q"})["Q"]
    assert q.valid and q.triangle_count == 3
    uv[loop].vector = (1.0000001, uv[loop].vector[1])
    with pytest.raises(ValueError, match="BEVEL_JOIN_BROKEN_EDGE e1"):
        measure_quilt_uvs(mesh, result, {"Q"})


def test_readback_uses_actual_loop_tessellation_and_checks_neighbouring_cuts():
    mesh, result, uv, _ = _stage()
    result.uv_cut_source_edge_ids = {"e1"}
    result.assembly.island_by_patch_id["B"] = "other"
    with pytest.raises(ValueError, match="BEVEL_JOIN_UNEXPECTED_STITCH"):
        measure_quilt_uvs(mesh, result, {"Q"})
    uv[2].vector = (.2, .2)
    q = measure_quilt_uvs(mesh, result, {"Q"})
    assert set(q) == {"Q"} and q["Q"].invalid_faces == {"f0"}
    assert q["Q"].overlaps == q["Q"].flipped == 1


def test_readback_also_rejects_a_weld_across_a_cut_inside_one_quilt():
    mesh, result, uv, _ = _stage()
    result.uv_cut_source_edge_ids = {"e1"}
    with pytest.raises(ValueError, match="BEVEL_JOIN_UNEXPECTED_STITCH e1"):
        measure_quilt_uvs(mesh, result, {"Q"})
    uv[4].vector = (1.1, 1.)
    with pytest.raises(ValueError, match="BEVEL_JOIN_DISCONNECTED"):
        measure_quilt_uvs(mesh, result, {"Q"})


def test_readback_refuses_missing_or_unsafe_data():
    mesh, result, uv, triangles = _stage()
    with pytest.raises(ValueError, match="BEVEL_JOIN_MISSING_ISLAND"):
        measure_quilt_uvs(mesh, result, {"other"})
    mesh.vertices[4].co = mesh.vertices[1].co
    with pytest.raises(ValueError, match="BEVEL_JOIN_SOURCE_DEGENERATE"):
        measure_quilt_uvs(mesh, result, {"Q"})
    triangles.pop()
    with pytest.raises(ValueError, match="BEVEL_JOIN_MISSING_TRIANGLES"):
        measure_quilt_uvs(mesh, result, {"Q"})
    uv[0].vector = (nan, 0.)
    with pytest.raises(ValueError, match="BEVEL_JOIN_INVALID_DATA"):
        measure_quilt_uvs(mesh, result, {"Q"})
    mesh.uv_layers.active = None
    with pytest.raises(ValueError, match="BEVEL_JOIN_MISSING_UVS"):
        measure_quilt_uvs(mesh, result, {"Q"})
    mesh.is_editmode = True
    with pytest.raises(ValueError, match="BEVEL_JOIN_EDIT_MODE"):
        measure_quilt_uvs(mesh, result, {"Q"})
