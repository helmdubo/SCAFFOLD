"""
Layer: tests

Rules:
- A strip's two boundary profiles and ends determine its chart.
- Changing the internal diagonals must not reverse the UV direction.
"""

from math import cos, dist, pi, sin, sqrt

import pytest

from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
from scaffold_core.layer_5_runtime.uv_quality import measure_uv_quality
from scaffold_core.pipeline.passes import run_pass_2_features
from scaffold_core.tests.fixtures.strip_patches import _mesh
from scaffold_core.tests.test_layer_4_features import ON, _pass_1, _skeleton


def _sector(flip, taper):
    """A quarter ring with 8 inner and 16 outer edges, seamed to a quad at either end."""
    points = {}
    for side, count in (("i", 8), ("o", 16)):
        for i in range(count + 1):
            t = i / count
            radius = 3.0 if side == "i" else 3.45 + taper * t
            points[f"{side}{i}"] = (radius * cos(t * pi / 2), radius * sin(t * pi / 2), 0.0)
    points.update(la=(3.0, -0.3, 0.0), lb=(3.45, -0.3, 0.0), ra=(-0.3, 3.0, 0.0), rb=(-0.3, 3.45 + taper, 0.0))
    faces = {}
    for i in range(8):
        p, q, r, t, s = f"i{i}", f"o{2*i}", f"o{2*i+1}", f"o{2*i+2}", f"i{i+1}"
        triangles = ((s, p, q), (s, q, r), (s, r, t)) if flip else ((p, q, r), (p, r, t), (p, t, s))
        for j, tri in enumerate(triangles):
            faces[f"f{i}_{j}"] = tri
    faces.update(left=("la", "lb", "o0", "i0"), right=("i8", "o16", "rb", "ra"))
    return _mesh("sector", points, faces, (("i0", "o0"), ("o16", "i8")))


def _area2(points):
    a, b, c = points
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


@pytest.mark.parametrize("taper", [0.0, 0.4])
def test_uneven_rails_keep_direction_stations_and_density_across_diagonal_flips(taper):
    layouts = []
    for flip in (False, True):
        source = _sector(flip, taper)
        ctx = run_pass_2_features(_pass_1(source), ON)
        (strip,) = ctx.feature_snapshot.constraints
        result = run_skeleton_solve(ctx)
        assert _skeleton(result, strip.patch_id).frame == "STRIP"
        assert result.uv_cut_source_edge_ids == {"e_i0_o0", "e_i8_o16"}
        pins = {p.source_vertex_id: p.uv for p in result.vertices if p.patch_id == strip.patch_id}
        assert len(pins) == 26
        layouts.append(pins)

        lengths = []
        for side, count in (("i", 8), ("o", 16)):
            keys = [f"{side}{i}" for i in range(count + 1)]
            xyz = [source.vertices[k].position for k in keys]
            uv = [pins[k] for k in keys]
            steps = [dist(a, b) for a, b in zip(xyz, xyz[1:])]
            lengths.append(sum(steps))
            assert all(v == pytest.approx(uv[0][1]) for u, v in uv)
            for (u, _), (next_u, _), step in zip(uv, uv[1:], steps):
                assert (next_u - u) / (uv[-1][0] - uv[0][0]) == pytest.approx(step / sum(steps))
        assert dist(pins["o0"], pins["o16"]) == pytest.approx(sum(lengths) / 2)
        for a, b in (("i0", "o0"), ("i8", "o16")):
            assert pins[a][0] == pytest.approx(pins[b][0])
            assert dist(pins[a], pins[b]) == pytest.approx(0.45 + taper / 2)

        triangles = [(0, f.id, tuple(source.vertices[v].position for v in f.vertex_ids),
                      tuple(pins[v] for v in f.vertex_ids)) for f in source.faces.values() if len(f.vertex_ids) == 3]
        quality = measure_uv_quality(triangles)[0]
        assert quality.valid and quality.source_degenerate == 0
        assert quality.stretch_max < 1.65
        for _, _, xyz, uv in triangles:
            assert 0.8 < sqrt(_area2(uv) / _area2(xyz)) < 1.35
    for key, uv in layouts[0].items():
        assert uv == pytest.approx(layouts[1][key], abs=1e-10)
