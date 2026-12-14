"""
Layer: tests

Rules:
- Exercise the single-chart API against synthetic geometry and independent UV values.
- Failed constraints keep the complete input map.
"""

from __future__ import annotations

import pytest

from scaffold_core.layer_5_runtime.conformal import solve_conformal

np = pytest.importorskip("numpy")


def _grid():
    xyz = np.array([(x, y, 0.) for y in range(3) for x in range(3)])
    tris = [(a, a + 1, a + 4) for a in (0, 1, 3, 4)] + [(a, a + 4, a + 3) for a in (0, 1, 3, 4)]
    uv = xyz[:, :2].copy()
    uv[[1, 3, 4, 7]] += ((.25, .2), (.25, -.1), (.25, .3), (-.25, -.2))
    return xyz, tris, uv


def _square():
    xyz = np.array([(0., 0., 0.), (1., 0., 0.), (1., 1., 0.), (0., 1., 0.)])
    return xyz, [(0, 1, 2), (0, 2, 3)], xyz[:, :2].copy()


def _det(points):
    a, b, c = points
    return np.linalg.det(np.stack((b - a, c - a)))


def test_two_anchors_leave_shared_coordinate_crossing_free_to_slide():
    xyz, tris, uv = _grid()
    config = dict(anchors={0: (0, 0), 8: (2, 2)}, proximity=0., shape_weight=0.)
    result = solve_conformal(xyz, tris, uv, equal_u=((1, 4), (4, 7)), equal_v=((3, 4, 5),), **config)
    reverse = solve_conformal(xyz, tris, uv, equal_u=((7, 4), (4, 1)), equal_v=((5, 4, 3),), **config)
    assert result.reason is None
    assert reverse.uv == result.uv
    solved = np.asarray(result.uv)
    assert np.ptp(solved[[1, 4, 7], 0]) == np.ptp(solved[[3, 4, 5], 1]) == 0
    assert np.allclose(solved, xyz[:, :2], atol=1.e-10)
    assert np.array_equal(uv[4], [1.25, 1.3])


def test_t_junction_with_one_fixed_axis_and_free_stem():
    xyz, tris, uv = _grid()
    result = solve_conformal(
        xyz, tris, uv, equal_v=((3, 4, 5),), equal_u=((1, 4),), anchors={4: (None, 1.25)},
        ordered=((3, 4, 5),), proximity=1.,
    )
    assert result.reason is None
    solved = np.asarray(result.uv)
    assert np.all(solved[[3, 4, 5], 1] == 1.25)
    assert solved[1, 0] == solved[4, 0] != solved[7, 0]
    assert solved[4, 0] != uv[4, 0]


def test_two_free_lines_rotate_together_and_preserve_station_order():
    xyz, tris, uv = _grid()
    groups = ((0, 4, 8), (3, 4, 5))
    result = solve_conformal(xyz, tris, uv, straight=groups, proximity=1.)
    reversed_lines = ((5, 4, 3), (8, 4, 0), (0, 4, 8))
    duplicate = solve_conformal(xyz, tris, uv, straight=reversed_lines, proximity=1.)
    assert result.reason is None
    assert duplicate.uv == result.uv
    for group in groups:
        line = np.asarray(result.uv)[list(group)]
        assert abs(_det(line)) < 1.e-10
        assert (line[1] - line[0]) @ (line[2] - line[1]) > 0
        assert abs(np.linalg.det([line[-1] - line[0], uv[group[-1]] - uv[group[0]]])) > 1.e-3


def test_free_line_accepts_consistent_moved_anchors_and_rejects_conflicting_ones():
    xyz, tris, uv = _grid()
    anchors = {0: (0., 0.), 4: (.9, .9), 8: (2., 2.)}
    result = solve_conformal(xyz, tris, uv, straight=((0, 4, 8),), anchors=anchors)
    assert result.reason is None
    assert all(result.uv[i] == p for i, p in anchors.items())
    anchors[4] = (.9, 1.1)
    failure = solve_conformal(xyz, tris, uv, straight=((0, 4, 8),), anchors=anchors)
    assert failure.reason == "LINE_CONFLICT"
    assert np.array_equal(failure.uv, uv)


def test_release_noncollinear_middle_station_repairs_flat_triangle():
    xyz, tris, uv = _square()
    uv[1] = (.5, .5)
    result = solve_conformal(xyz, tris, uv, anchors={0: uv[0], 2: uv[2]}, proximity=0., shape_weight=0.)
    assert result.reason is None
    assert np.allclose(result.uv, xyz[:, :2], atol=1.e-10)
    refusal = solve_conformal(xyz, tris, uv, equal_v=((0, 1, 2),))
    assert refusal.reason == "COLLAPSED_UV"
    assert np.array_equal(refusal.uv, uv)


def test_local_shape_step_restores_fold_with_frozen_surroundings():
    xyz, tris, uv = _square()
    uv[2] = (1., -.2)
    assert _det(uv[list(tris[0])]) < 0 < _det(uv[list(tris[1])])
    result = solve_conformal(
        xyz, tris, uv, shape_weight=12., shape_steps=4, density=1., shape_faces=(0,),
        proximity=.01, anchors={3: uv[3]},
    )
    assert result.reason is None
    assert result.uv[3] == tuple(uv[3])
    for tri in tris:
        solved = np.asarray(result.uv, dtype=np.float32)[list(tri)]
        assert _det(solved) > .99


def test_density_target_and_shape_subset_are_independent_of_axis_equalities():
    xyz, tris, uv = _grid()
    base = dict(density=2., proximity=.01, shape_weight=2., equal_u=((1, 4, 7),), equal_v=((3, 4, 5),))
    reference = solve_conformal(xyz, tris, uv, **base, shape_faces=())
    local = solve_conformal(xyz, tris, uv, **base, shape_faces=(0,))
    full = solve_conformal(xyz, tris, uv, **base)
    assert reference.reason is local.reason is full.reason is None
    expected = np.linalg.norm(xyz[8] - xyz[0]) * 2.
    spans = []
    for test in (reference, local, full):
        solved = np.asarray(test.uv)
        assert solved[1, 0] == solved[4, 0] and solved[3, 1] == solved[4, 1]
        spans.append(np.linalg.norm(solved[8] - solved[0]))
    assert spans[0] < spans[1] < spans[2]
    assert abs(spans[-1] - expected) < .05


def test_source_vertex_duplicates_on_two_banks_of_a_slit_stay_distinct():
    # Four triangles around a center, opened between sites 1 and 5.
    xyz = [(0., 0., 1.), (1., 0., 0.), (0., 1., 0.), (-1., 0., 0.), (0., -1., 0.), (1., 0., 0.)]
    tris = [(0, i, i + 1) for i in range(1, 5)]
    uv = [(0., 0.)] + [(np.cos(t), np.sin(t)) for t in np.arange(5) * np.pi / 3]
    result = solve_conformal(xyz, tris, uv, proximity=0., shape_weight=0., anchors={0: uv[0], 1: uv[1]})
    assert result.reason is None
    assert np.allclose(result.uv, uv, atol=1.e-10)
    assert result.uv[1] != result.uv[5]


def test_flip_exception_is_per_triangle():
    xyz, tris, uv = _square()
    uv[2] = (1., -.2)
    old = dict(enumerate(uv))
    assert solve_conformal(xyz, tris, uv, anchors=old).reason == "FLIPPED_UV"
    res = solve_conformal(xyz, tris, uv, anchors=old, allow_existing_flips=True)
    assert res.reason is None and np.array_equal(res.uv, uv)
    refusal = solve_conformal(xyz, tris, uv, anchors={**old, 2: (-1., 1.)}, allow_existing_flips=True)
    assert refusal.reason == "FLIPPED_UV" and np.array_equal(refusal.uv, uv)


@pytest.mark.parametrize("kwargs,reason", [
    ({"anchors": {0: (0., 0.), 1: (1., 0.)}, "equal_u": ((0, 1),)}, "ANCHOR_CONFLICT"),
    ({"proximity": 0., "anchors": {0: (0., 0.)}}, "MISSING_GAUGE"),
    ({"ordered": ((0, 2, 1),)}, "ORDER_CHANGED"),
    ({"anchors": {-1: (None, 2.)}}, "INVALID_INDEX"),
    ({"anchors": {1: (np.inf, None)}}, "INVALID_ANCHOR"),
    ({"equal_u": ((0, 99),)}, "INVALID_INDEX"),
    ({"shape_faces": (-1,)}, "INVALID_INDEX"),
    ({"shape_weight": -1.}, "INVALID_INPUT"),
    ({"straight": ((1, 2, 1),)}, "DEGENERATE_LINE"),
])
def test_named_failure_preserves_input(kwargs, reason):
    xyz, tris, uv = _grid()
    result = solve_conformal(xyz, tris, uv, **kwargs)
    assert result.reason == reason
    assert np.array_equal(result.uv, uv)


def test_zero_area_source_and_unanchored_component_are_not_regularized_away():
    xyz, tris, uv = _square()
    xyz[1] = xyz[0]
    assert solve_conformal(xyz, tris, uv).reason == "DEGENERATE_SOURCE"
    xyz, tris, uv = _square()
    split = np.array(tris + [tuple(v + 4 for v in tri) for tri in tris])
    result = solve_conformal(
        np.vstack((xyz, xyz + 2)), split, np.vstack((uv, uv + 2)), anchors={0: uv[0], 1: uv[1]}, proximity=0.,
    )
    assert result.reason == "DISCONNECTED_CHART"

