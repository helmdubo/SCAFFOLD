"""
Layer: tests

Rules:
- Exercise the constrained pass between Blender fill and chart placement.
- Retain cut topology, chart independence and the ordinary fill on refusal.
"""

from types import SimpleNamespace as Record

import pytest

from scaffold_core.layer_5_runtime import quilt_fill as fill
from scaffold_core.layer_5_runtime.uv_quality import uv_sites


def _case():
    # The first three boundary stations lie on one row in the seed UV.
    # They actually make a triangle. The interior station must be released.
    points = ((0., 0., 0.), (1., -.2, 0.), (2., 0., 0.), (0., 1., 0.))
    faces = {"f0": (0, 1, 2, 3)}
    tri = {"f0": ((0, 1, 2), (2, 3, 0))}
    seed = {"f0": ((0., 0.), (1., 0.), (2., 0.), (0., 1.))}
    a, b, c = (Record(patch_id="p", vertex_id=str(i)) for i in range(3))
    run = Record(run_id="r", kind="SHARED_B", start=a, end=c, stations=(b,))
    snap = Record(island_id="i", frame="UNFOLDED", runs=(run,), rows_a=(), rows_b=(), ladder_ties=())
    result = Record(assembly=Record(island_by_patch_id={"p": "i"}), patch_by_source_face={"f0": "p"}, vertices=(),
                    constraints=(snap,), vertex_by_face_corner={("f0", f"v{i}"): str(i) for i in range(4)})
    return result, faces, points, tri, seed


def test_sites_use_complete_edges_not_a_coordinate_bucket():
    faces = ((0, 1, 2), (2, 1, 3))
    coords = ((0., 0.), (1., 0.), (0., 1.), (0., 1.), (1., 0.), (1., 1.))
    assert uv_sites(faces, coords) == (0, 1, 2, 2, 1, 5)
    assert uv_sites(faces, (*coords[:4], (2., 0.), coords[-1])) == tuple(range(6))
    assert uv_sites((faces[0], (2, 4, 5)), coords) == tuple(range(6))
    with pytest.raises(ValueError, match="CORNER_COUNT"):
        uv_sites(faces, coords[:-1])


def test_release_only_the_automatic_interior_station_then_apply_layout():
    result, faces, xyz, tris, seed = _case()

    def place(data):
        return {"f0": tuple((u, v + 3.) for u, v in data["f0"])}, {"used": True}

    after, info, diagnostics = fill.refine_quilts(result, faces, xyz, tris, seed, place)
    assert diagnostics == {"i": "SLIDING_RELEASED 1"}
    assert info["used"] and after["f0"][0][1] == after["f0"][2][1]
    assert 2.5 < after["f0"][1][1] < after["f0"][0][1]
    assert fill._score(xyz, tris["f0"], after["f0"]).valid
    assert seed["f0"][1] == (1., 0.)


@pytest.mark.parametrize("frame", ["STRIP", "LADDER"])
def test_profiles_remain_owned_by_their_layout(frame):
    result, faces, xyz, tris, seed = _case()
    result.constraints[0].frame = frame
    assert fill.refine_quilts(result, faces, xyz, tris, seed, None) == (seed, {}, {})


def test_failed_solve_uses_the_unmodified_fill(monkeypatch):
    monkeypatch.setattr(fill, "solve_conformal", lambda *a, **k: Record(reason="NO_CONVERGENCE"))
    args = _case()
    assert fill.refine_quilts(*args, None) == (args[-1], {}, {"i": "NO_CONVERGENCE"})


def test_nonmanifold_sites_not_refined():
    result, faces, xyz, tris, seed = _case()
    for f in ("f1", "f2"):
        faces[f] = (1, 0, 3)
        result.patch_by_source_face[f] = "p"
    assert fill.refine_quilts(result, faces, xyz, tris, seed, None) == (seed, {}, {"i": "NONMANIFOLD"})


def test_invalid_layout_never_writes_the_attempt():
    args = _case()

    def layout(data):
        if data != args[-1]:
            raise ValueError("HEIGHT_CUT_COLLISION")
        return data, {"baseline": True}

    restored, info, diagnostics = fill.refine_quilts(*args, layout)
    assert restored == args[-1] and info["baseline"]
    assert diagnostics == {"i": "LAYOUT_REFUSED HEIGHT_CUT_COLLISION"}


def test_actual_cut_is_preserved_after_layout():
    result, faces, xyz, tris, seed = _case()
    faces["f1"] = (2, 1, 3)
    result.assembly.island_by_patch_id["q"] = "j"
    result.patch_by_source_face["f1"] = "q"
    seed["f1"] = ((5., 0.), (4., 0.), (4., 1.))

    def layout(data):
        if data == seed:
            return data, {}
        return dict(data, f1=(data["f0"][2], data["f0"][1], (4., 1.))), {}

    assert fill.refine_quilts(result, faces, xyz, tris, seed, layout) == (seed, {}, {"i": "CUT_CHANGED"})


def test_grid_rows_follow_only_the_proven_strip_side_and_survive_a_quarter_turn():
    # The second patch uses the same physical side across a cut.
    a, b, c, d, e, f = [Record(patch_id="p", vertex_id=str(i)) for i in range(6)]
    def run(label, kind, first, last, mid=()):
        return Record(run_id=label, kind=kind, start=first, end=last, stations=mid)
    runs = (run("bottom", "SHARED_B", a, c, (b,)), run("end", "FREE", c, f),
            run("top", "SHARED_B", f, d, (e,)), run("start", "FREE", d, a))
    snap = Record(island_id="i", frame="STRIP", runs=runs, rows_a=(), rows_b=(), ladder_ties=())
    result = Record(assembly=Record(island_by_patch_id={"p": "i", "q": "j"}),
                    patch_by_source_face={"f0": "p", "f1": "p", "f2": "q"}, vertices=(),
                    constraints=(snap,), vertex_by_face_corner={
                        (face, f"v{i}"): str(i) for face in ("f0", "f1") for i in range(6)})
    faces = {"f0": (0, 1, 4, 3), "f1": (1, 2, 5, 4), "f2": (0, 3, 6)}
    xyz = tuple((float(i % 3), float(i // 3), 0.) for i in range(6)) + ((-1., 0., 0.),)
    tris = {key: ((0, 1, 2), (0, 2, 3)) for key in ("f0", "f1")}
    seed = {"f0": ((0., 0.), (1., 0.), (1.1, 1.), (.1, 1.)),
            "f1": ((1., 0.), (2., 0.), (2.1, 1.), (1.1, 1.)),
            "f2": ((6., 1.), (5.8, 2.), (5., 1.))}
    def place(data):
        return {k: tuple((-v, u) for u, v in row) for k, row in data.items()}, {}
    marks = []
    original = place(seed)[0]
    assert fill.refine_quilts(result, faces, xyz, tris, seed, place)[0] == original
    after, _, notes = fill.refine_quilts(result, faces, xyz, tris, seed, place, strip_rows=True, assignments=marks)
    assert notes == {"i": "SLIDING_GRID 2 rows, 3 guides"}
    assert after["f2"] == original["f2"]
    assert len(marks) == 8
    for fi, offset, axis in marks:
        assert fi in (0, 1)
        poly = after[f"f{fi}"]
        coord = "UV".index(axis)
        assert poly[offset][coord] == poly[(offset + 1) % 4][coord]


def _panel(taper=.15, rotate=False):
    """A square support, two row stations and a parallel continuation."""
    faces = {"f0": (0, 1, 4, 3), "f1": (1, 2, 5, 4)}
    triangles = {f: ((0, 1, 2), (0, 2, 3)) for f in faces}
    xyz = tuple((0., float(i % 3) - (taper if i in (4, 5) else 0.), 2. * (i // 3)) for i in range(6))
    uv = [(float(i % 3), 2. * (i // 3)) for i in range(6)]
    seed = {f: tuple((-v, u) if rotate else (u, v) for u, v in (uv[i] for i in vs)) for f, vs in faces.items()}
    ends = [Record(patch_id="p", vertex_id=str(i)) for i in range(6)]

    def run(line, a, b, target, station=None):
        row = station is not None
        if rotate and not row:
            target = -target
        along_u = row != rotate
        return Record(run_id=line, line_id=line, start=ends[a], end=ends[b],
                      stations=(station,) if row else (), kind="SHARED_B" if along_u else "SHARED_A",
                      delta_a=target if along_u else None, delta_b=None if along_u else target)

    runs = (run("base", 0, 2, 2., Record(patch_id="p", vertex_id="1", fraction=.5)),
            run("top", 5, 3, taper - 2., Record(patch_id="p", vertex_id="4", fraction=1. / (2. - taper))),
            run("middle", 1, 4, 2.), run("last", 2, 5, 2.))
    snap = Record(island_id="i", frame="FRAME_FREE", runs=runs, rows_a=(), rows_b=(), ladder_ties=())
    result = Record(assembly=Record(island_by_patch_id={"p": "i"}), patch_by_source_face=dict.fromkeys(faces, "p"),
                    vertices=(Record(pinned=True, island_id="i"),), constraints=(snap,),
                    vertex_by_face_corner={(f, f"v{i}"): str(i) for f, vs in faces.items() for i in vs})
    return result, faces, xyz, triangles, seed


@pytest.mark.parametrize("rotate", [False, True])
@pytest.mark.parametrize("taper", [.15, -.15])
def test_signed_row_targets_recover_the_taper_in_both_frames(rotate, taper):
    args = _panel(taper, rotate)
    output, _, notes = fill.refine_quilts(*args, None)
    assert notes == {"i": "SLIDING_SLOPES 2"}
    a, b = int(rotate), int(not rotate)
    left, right = output.values()
    assert left[0][a] == left[3][a]
    assert left[1] == right[0] and left[2] == right[3]
    for quad in (left, right):
        assert quad[0][b] == quad[1][b] and quad[2][b] == quad[3][b]
        assert quad[1][a] - quad[2][a] == pytest.approx(taper, abs=1.e-6)
    assert left[2][a] - left[3][a] == pytest.approx(1. - taper, abs=1.e-6)


@pytest.mark.parametrize("taper", [0., .0001])
def test_rectangle_and_existing_g5_drift_keep_the_input(taper):
    args = _panel(taper)
    assert fill.refine_quilts(*args, None) == (args[-1], {}, {})


@pytest.mark.parametrize("scale", [.001, 1., 100.])
def test_support_proof_is_invariant_to_object_units(scale):
    result, faces, xyz, tri, seed = _panel()
    # A tiny offset of the upper row gives a nonzero diagonal residual.
    xyz = tuple((x * scale, (y + z * 1.e-6) * scale, z * scale) for x, y, z in xyz)
    seed = {f: tuple((u * scale, v * scale) for u, v in row) for f, row in seed.items()}
    for run in result.constraints[0].runs:
        if run.delta_a is not None:
            run.delta_a *= scale
        else:
            run.delta_b *= scale
    output, _, notes = fill.refine_quilts(result, faces, xyz, tri, seed, None)
    assert notes == {"i": "SLIDING_SLOPES 2"}
    for quad in output.values():
        assert (quad[1][0] - quad[2][0]) / scale == pytest.approx(.15, abs=1.e-6)


def test_a_support_at_the_far_end_blocks_the_whole_continuation():
    args = _panel()
    def layout(data):
        return data, {}
    layout.axis_edges = (("f1", 1, 2),)
    assert fill.refine_quilts(*args, layout) == (args[-1], {}, {})


def test_width_difference_alone_cannot_prove_a_square_support():
    result, faces, xyz, tri, seed = _panel()
    skew = tuple((x, y + .05 * z, z) for x, y, z in xyz)
    assert fill.refine_quilts(result, faces, skew, tri, seed, None) == (seed, {}, {})


def test_wrong_sign_or_a_lost_slope_rejects_the_attempt(monkeypatch):
    args = _panel()
    monkeypatch.setattr(fill, "solve_conformal", lambda xyz, tris, uv, **kw: Record(reason=None, uv=uv))
    assert fill.refine_quilts(*args, None) == (args[-1], {}, {"i": "SLOPE_LOST"})


def test_two_distinct_lines_claiming_one_row_cannot_prove_a_taper():
    args = _panel()
    snap = args[0].constraints[0]
    snap.runs += (Record(**dict(vars(snap.runs[0]), line_id="ambiguous", run_id="other")),)
    assert fill.refine_quilts(*args, None) == (args[-1], {}, {})


@pytest.mark.parametrize("cut", [False, True])
def test_propagation_ends_at_a_different_row_or_the_other_side_of_a_cut(cut):
    _, faces, xyz, _, seed = _panel()
    # The physical side (1, 4) occurs twice. Its two UV uses may be independent
    # even when both sides refer to the very same structural lines.
    if cut:
        seed["f1"] = tuple((u + 3., v) for u, v in seed["f1"])
    uv = tuple(p for row in seed.values() for p in row)
    ids = uv_sites(tuple(faces.values()), uv)
    points = [xyz[i] for vs in faces.values() for i in vs]
    left, right = ids[:4], ids[4:]
    lines = [(1, 2), (5, 6)]
    rows = {(left[0], left[1]): {("base", 1.)}, (left[3], left[2]): {("top", .85)},
            (right[0], right[1]): {("base" if cut else "another", 1.)},
            (right[3], right[2]): {("top", 1.)}}
    anchors, slopes = fill._slope_anchors(points, (left, right), uv, (lines, []), (rows, {}), set())
    assert len(slopes) == 1
    assert lines == [(5, 6)] and set(anchors) == set(left)


def test_release_requires_a_proven_reversal_on_the_same_surface_line():
    from dataclasses import replace
    from scaffold_core.layer_5_runtime.constraints import RunConstraint, RunEnd

    def step(key, start, end, delta):
        a, b = (RunEnd("p", v, v, v, 0., 1.) for v in (start, end))
        return RunConstraint(key, "rail", "pc", "ch", (key,), "SHARED_A", "AXIS_B",
                             a, b, (), None, delta, False, ())

    first = step("left", "a", "b", 1.)
    second = step("right", "b", "c", -.5)
    sites = {("p", v): i for i, v in enumerate("abc")}

    def conflicts(other):
        return fill._reverse_runs(Record(runs=(first, other)), sites)

    assert conflicts(second) == {"left", "right"}
    assert conflicts(step("right", "c", "b", .5)) == {"left", "right"}
    assert not conflicts(replace(second, line_id="other"))
    assert not conflicts(replace(second, delta_b=.5))
    assert not conflicts(replace(second, issues=("CONTRADICTION_B",)))
    assert not conflicts(replace(second, unmeasured=True))
    assert not conflicts(step("same", "b", "a", -1.))
    sites["p", "c"] = None
    assert not conflicts(second)
