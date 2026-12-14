"""
Layer: tests

Rules:
- Recompute from the original map, independent of the order of user actions.
- Match corners across full UV edges only. Protect seams, pins and other charts.
"""

from math import cos, sin

import pytest

from scaffold_core.layer_5_runtime.uv_marks import edit_map, seed_map, solve_joined_guides


def strip(n, sign=1):
    xyz = tuple((i, j, 0) for i in range(n + 1) for j in (0, 1))
    faces = tuple((i, i + 2, i + 3, i + 1) for i in range(0, 2 * n, 2))
    tris = tuple(tri for k in range(0, 4 * n, 4) for tri in ((k, k + 1, k + 2), (k, k + 2, k + 3)))
    uv = tuple((x + .08 * sin(y * 2 + x * .8), sign * (y + .15 * cos(x * .3) + .1 * x))
               for face in faces for i in face for x, y, _ in [xyz[i]])
    return xyz, faces, tris, uv


def apply(mesh, action, prev=None, **kw):
    return edit_map(*mesh[:3], prev.uv if prev else mesh[3], action,
                    previous=prev.state if prev else None, **kw)


def test_cumulative_edits_match_direct_solution_and_reverse_removal():
    mesh = strip(75)
    counts = (4, 34, 68, 75)
    history = []
    prev = None
    start = 0
    for n in counts:
        prev = apply(mesh, "V", prev, edges=range(start * 4, n * 4, 4))
        assert (prev.charts, prev.edges) == (1, n)
        assert len({prev.uv[i][1] for i in range(0, n * 4, 4)}) == 1
        assert prev == apply(mesh, "V", edges=reversed(range(0, n * 4, 4)))
        history.append(prev)
        start = n
    reverse = None
    for lo, hi in reversed(list(zip((0,) + counts, counts))):
        reverse = apply(mesh, "V", reverse, edges=range(lo * 4, hi * 4, 4))
        prev = apply(mesh, "CLEAR", prev, edges=range(lo * 4, hi * 4, 4))
        if lo:
            assert prev == history[counts.index(lo)]
    assert reverse == history[-1]
    assert prev.uv == mesh[3] and not any(prev.state)


@pytest.mark.parametrize("sign", [-1, 1])
def test_both_axis_constraints_and_quarter_turn(sign):
    mesh = strip(5, sign)
    rail = range(0, 20, 4)
    turn = apply(mesh, "U", edges=rail)
    end = apply(mesh, "V", turn, edges=(3,))
    assert len({end.uv[i][0] for i in rail}) == 1
    assert end.uv[0][1] == end.uv[3][1]
    assert end == apply(mesh, "U", apply(mesh, "V", edges=(3,)), edges=rail)
    assert apply(mesh, "RESET", end, points=(2,)).uv == mesh[3]
    done = apply(mesh, "FINISH", end, edges=(2,))
    assert done.uv == end.uv and not any(done.state)


def test_break_ends_an_oblique_line_but_preserves_the_site():
    mesh = strip(12)
    line = apply(mesh, "LINE", edges=range(0, 48, 4))
    a, b = line.uv[0], line.uv[-3]
    assert abs(b[0] - a[0]) > 1 and abs(b[1] - a[1]) > .1
    assert all(abs((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) < 2e-5
               for p in line.uv[::4])
    bend = apply(mesh, "BREAK", line, points=(24,))
    assert bend.uv[24] == bend.uv[21] and bend.uv != line.uv
    assert apply(mesh, "CLEAR", bend, points=(21,)) == line


def test_closed_lines_require_breaks_and_branches_end_without_continuation():
    mesh = strip(3)
    loop = (0, 4, 8, 9, 10, 6, 2, 3)
    with pytest.raises(ValueError, match="MARK_CLOSED_LINE"):
        apply(mesh, "LINE", edges=loop)
    stops = apply(mesh, "BREAK", points=(0, 9, 10, 3))
    assert apply(mesh, "LINE", stops, edges=loop).edges == len(loop)
    assert apply(mesh, "LINE", edges=(0, 4, 1)).uv == mesh[3]


def test_anchor_conflict_native_pins_and_single_anchor():
    mesh = strip(5)
    points = apply(mesh, "ANCHOR", points=(0, 1))
    assert points.uv == mesh[3]
    with pytest.raises(ValueError, match="ANCHOR_CONFLICT"):
        apply(mesh, "V", points, edges=(0,))
    with pytest.raises(ValueError, match="ANCHOR_CONFLICT"):
        apply(mesh, "V", edges=(0,), pins=(0, 1))
    line = apply(mesh, "V", edges=(0, 4))
    fixed = apply(mesh, "ANCHOR", line, points=(0,))
    assert apply(mesh, "V", fixed, edges=(8, 12)).uv[0] == line.uv[0]
    with pytest.raises(ValueError, match="MARK_PIN_CONFLICT"):
        apply(mesh, "RESET", fixed, points=(0,), pins=(0,))


def test_cut_with_one_coincident_endpoint_and_stale_session():
    xyz, faces, tris, uv = strip(2)
    # The edge between faces shares only one UV endpoint.
    split = (*uv[:-1], (uv[-1][0] + .2, uv[-1][1]))
    mesh = xyz, faces, tris, split
    result = apply(mesh, "V", edges=(0,), hidden=(4,))
    assert result.uv[4:] == split[4:] and not any(result.state[4:])
    assert result.uv[1] != split[4]
    with pytest.raises(ValueError, match="MARK_HIDDEN_ISLAND"):
        apply(mesh, "V", edges=(0,), hidden=(3,))
    with pytest.raises(ValueError, match="MARK_STALE"):
        edit_map(*mesh, "RESET", edges=(0,), previous=result.state)
    assert edit_map(*mesh, "FINISH", edges=(0,), previous=result.state).uv == split
    with pytest.raises(ValueError, match="MARK_SELECT_UV_SIDE"):
        apply(mesh, "U", edges=(1, 7), mesh_selection=True)
    with pytest.raises(ValueError, match="MARK_SELECT_UV_SIDE"):
        apply(mesh, "ANCHOR", points=(1, 4), mesh_selection=True)
    one_side = apply(mesh, "U", edges=(1,))
    assert apply(mesh, "U", one_side, edges=(1, 7), mesh_selection=True) == one_side


def test_same_uv_different_faces_independent_and_cut_cannot_disappear(monkeypatch):
    from scaffold_core.layer_5_runtime import conformal

    xyz, faces, tris, uv = strip(2)
    split = tuple(uv[:4] + tuple((x + 3, y) for x, y in uv[4:]))
    mesh = xyz, faces, tris, split
    first = apply(mesh, "V", edges=(0,))
    both = apply(mesh, "V", first, edges=(4,))
    assert both.uv[:4] == first.uv[:4]
    removed = apply(mesh, "CLEAR", both, edges=(4,))
    assert (removed.uv, removed.state) == (first.uv, first.state)
    # A proposed map which happens to sew the old cut is not a valid edit.
    aligned = tuple((xyz[i][0], xyz[i][1]) for f in faces for i in f)
    two = tuple(aligned[:4] + tuple((x + 2, y) for x, y in aligned[4:]))
    monkeypatch.setattr(conformal, "solve_conformal", lambda *a, **k: conformal.ConformalResult(aligned[4:]))
    with pytest.raises(ValueError, match="MARK_CUT_CHANGED"):
        apply((xyz, faces, tris, two), "V", edges=(4,))


def test_three_sided_edge_is_rejected_only_on_the_touched_chart():
    xyz = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1))
    faces = ((0, 1, 2), (1, 0, 3), (0, 1, 4), (2, 3, 4))
    triangles = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11))
    uv = ((0, .1), (1, .3), (0, 1), (1, .3), (0, .1), (0, -1),
          (0, .1), (1, .3), (0, 1), (4, .1), (5, .3), (4, 1))
    mesh = xyz, faces, triangles, uv
    with pytest.raises(ValueError, match="MARK_NONMANIFOLD_EDGE"):
        apply(mesh, "V", edges=(0,))
    assert apply(mesh, "V", edges=(9,)).uv[:9] == uv[:9]


def test_generated_axes_remain_editable_and_survive_revert_after_last_unmark():
    xyz, faces, tris, _ = strip(3)
    uv = tuple((x + (.1 * y if x in (1, 2) else 0), y) for f in faces for i in f for x, y, _ in [xyz[i]])
    assignments = [(j, k, "V") for j in range(3) for k in (0, 2)] + [(0, 3, "U"), (2, 1, "U")]
    seed = seed_map(faces, uv, assignments)
    mesh = xyz, faces, tris, uv
    same = edit_map(*mesh, "V", edges=(0,), previous=seed)
    assert same.uv == uv and same.state == seed and same.edges == 8
    edited = apply(mesh, "U", same, edges=(1,))
    assert edited.uv[1][0] == edited.uv[2][0] and edited.uv != uv
    assert edited.uv[0][1] == edited.uv[9][1] and edited.uv[3][1] == edited.uv[10][1]
    empty = apply(mesh, "CLEAR", edited, edges=range(12))
    assert not empty.edges and any(empty.state)
    assert apply(mesh, "RESET", empty, points=(0,)) == same
    done = apply(mesh, "FINISH", edited, edges=(1,))
    assert not any(done.state) and done.uv == edited.uv
    with pytest.raises(ValueError, match="MARK_GRID_MISMATCH"):
        seed_map(faces, uv, [(0, 0, "U")])
    with pytest.raises(ValueError, match="MARK_INVALID_GRID"):
        seed_map(faces, uv, [(0, 4, "U")])


def _sides(start, n):
    return (tuple(range(start, start + 4*n, 4)), (start + 4*n - 3,),
            tuple(range(start + 2, start + 4*n, 4)), (start + 3,))


def _joined(n):
    """A thin attached row belongs to the chart, outside the four guides."""
    xyz, faces, tris, _ = strip(n)
    base = len(xyz)
    xyz += tuple((i, -.16, 0) for i in range(n + 1))
    faces += tuple((base + i, base + i + 1, 2*i + 2, 2*i) for i in range(n))
    tris += tuple(t for k in range(n*4, n*8, 4) for t in ((k, k + 1, k + 2), (k, k + 2, k + 3)))
    uv = tuple((x + .01 * sin(x), y + .07 * sin(x) + .1 * x)
               for face in faces for i in face for x, y, _ in [xyz[i]])
    return xyz, faces, tris, uv, {"joined": (frozenset(range(2 * n)), _sides(0, n))}


@pytest.mark.parametrize("rail", ["V", "U"])
def test_joined_guides_move_the_complete_chart_and_preserve_area(rail):
    xyz, faces, tris, uv, groups = _joined(8)
    if rail == "U":
        uv = tuple((-v, u) for u, v in uv)
    out, marks, notes = solve_joined_guides(xyz, faces, tris, uv, groups)
    assert notes == (f"JOINED_GUIDES joined APPLIED {rail} 18 edges",)
    assert len(marks) == 18
    assert out[32:] != uv[32:]
    assert all(out[i] == out[32 + i + 3] and out[i + 1] == out[32 + i + 2] for i in range(0, 32, 4))
    seed = seed_map(faces, out, marks)
    assert edit_map(xyz, faces, tris, out, rail, previous=seed, edges=(0,)).uv == out

    def area(points):
        return sum((u - x) * (b - y) - (v - y) * (a - x)
                   for tri in tris for (x, y), (u, v), (a, b) in [tuple(points[i] for i in tri)])

    assert area(out) == pytest.approx(area(uv), rel=1e-6)
    fs, sides = groups["joined"]
    reverse = {"joined": (fs, tuple(path[::-1] for path in sides))}
    assert solve_joined_guides(xyz, faces, tris, uv, reverse) == (out, marks, notes)


def test_new_frame_relaxes_the_original_spacing_more_than_the_same_manual_marks():
    mesh = _joined(8)
    _, (a, b, c, d) = mesh[-1]["joined"]
    automatic, _, _ = solve_joined_guides(*mesh)
    manual = apply(mesh, "U", apply(mesh, "V", edges=a + c), edges=b + d).uv

    def spacing_error(uv):
        widths = [uv[i + 1][0] - uv[i][0] for i in a]
        return (max(widths) - min(widths)) / max(widths)

    assert spacing_error(automatic) < 0.00025
    assert 0.0005 < spacing_error(manual) < 0.002


def test_bad_guide_on_one_chart_cannot_cancel_or_stitch_another():
    xyz, faces, tris, uv = strip(8)
    split = uv[:16] + tuple((x + 3, y) for x, y in uv[16:])
    left = frozenset(range(4)), _sides(0, 4)
    right = frozenset(range(4, 8)), _sides(16, 4)
    together = solve_joined_guides(xyz, faces, tris, split, {"right": right, "left": left})
    out, marks, notes = together
    assert len(marks) == 20 and all("APPLIED" in note for note in notes)
    assert out[13] != out[16]
    assert together == solve_joined_guides(xyz, faces, tris, split, {"left": left, "right": right})
    bad = right[0], right[1][:2] + (left[1][0], right[1][-1])
    partial, accepted, notes = solve_joined_guides(xyz, faces, tris, split, {"left": left, "right": bad})
    assert partial == out[:16] + split[16:]
    assert len(accepted) == 10 and "REFUSED FOREIGN_SIDE" in notes[1]


def test_height_mode_translates_the_complete_joined_chart_after_rescaling():
    xyz, faces, tris, uv, groups = _joined(8)
    uv = tuple((u + 2.5, v - 3.75) for u, v in uv)
    args = xyz, faces, tris, uv, groups
    free, marks, notes = solve_joined_guides(*args)
    assert solve_joined_guides(*args, centered=False) == (free, marks, notes)
    centered, shifted_marks, shifted_notes = solve_joined_guides(*args, centered=True)
    assert centered != free and shifted_marks == marks and shifted_notes == notes

    def origin(coords):
        u, v = zip(*coords)
        return min(u), (min(v) + max(v)) / 2

    assert origin(centered) == pytest.approx(origin(uv), abs=3e-7)
    for axis in (0, 1):
        shifts = [a[axis] - b[axis] for a, b in zip(centered, free)]
        assert max(shifts) - min(shifts) < 1e-6


def test_automatic_guides_preserve_an_existing_cut_even_after_float32_rounding(monkeypatch):
    from scaffold_core.layer_5_runtime import conformal

    xyz, faces, tris, _ = strip(2)
    aligned = tuple((xyz[i][0], xyz[i][1]) for f in faces for i in f)
    split = aligned[:4] + tuple((x + 2, y) for x, y in aligned[4:])
    monkeypatch.setattr(conformal, "solve_conformal",
                        lambda *a, **kw: conformal.ConformalResult(tuple((x + 1e-9, y) for x, y in aligned[4:])))
    out, marks, notes = solve_joined_guides(xyz, faces, tris, split, {"r": ({1}, _sides(4, 1))})
    assert out == split and not marks and "REFUSED CUT_CHANGED" in notes[0]


def test_automatic_guides_decline_incomplete_data_and_extreme_stretch():
    xyz, faces, tris, uv = strip(8)
    fs, sides = frozenset(range(8)), _sides(0, 8)
    wedge = tuple((x, y * (1 + 3 * x / 8), z) for x, y, z in xyz)
    for points, triangles, claimed, rails, reason in (
        (xyz, tris, fs - {1}, sides, "CHART_MISMATCH"),
        (xyz, tris, fs, sides[:3], "MISSING_SIDE"),
        (xyz, tris[:-1], fs, sides, "INCOMPLETE_TESSELLATION"),
        (xyz, tris, fs, ((0, 0), *sides[1:]), "DUPLICATE_EDGE"),
        (xyz, tris, fs, ((0, 12), *sides[1:]), "DISCONNECTED_SIDE"),
        (xyz, tris, fs, (sides[0], sides[2], sides[1], sides[3]), "INVALID_CONTOUR"),
        (wedge, tris, fs, sides, "STRETCH_BUDGET"),
    ):
        out, marks, notes = solve_joined_guides(points, faces, triangles, uv, {"g": (claimed, rails)})
        assert out == uv and not marks and f"REFUSED {reason}" in notes[0], notes
