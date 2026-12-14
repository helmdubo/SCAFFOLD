"""
Layer: pipeline

Rules:
- Apply the optional height convention to completed UV charts, after G5.
- Use one datum for the selection and one direct similarity per quilt.
- Never change a solve, pack the charts, or infer a seam from UV proximity.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import cos, fsum, hypot, isfinite, radians
from struct import error as StructError, pack, unpack
from typing import Callable

from scaffold_core.layer_0_source.snapshot import SourceMeshSnapshot
from scaffold_core.layer_2_geometry.measures import dot, length, normalize, scale as times, subtract
from scaffold_core.layer_5_runtime.pins import AXIS_PARALLEL_TOLERANCE, SolveResult
from scaffold_core.layer_5_runtime.strip_development import DEVELOPED_FRAME


_UP = (0., 0., 1.)
_PARALLEL = cos(radians(0.1))
_SEARCH_CONE = cos(radians(45)) - 1e-8


@dataclass(frozen=True)
class HeightLayout:
    """The same reference direction guides the optional fill and final placement."""

    place: Callable
    axis_edges: frozenset[tuple[str, int, int]]

    def __call__(self, uv):
        return self.place(uv)


def _upright(a, b, points, heights):
    dz = abs(heights[b] - heights[a])
    return dz > 1e-9 and dz >= _PARALLEL * length(subtract(points[b], points[a]))


def _geometry(source, matrix_world):
    try:
        matrix = tuple(tuple(float(v) for v in row) for row in matrix_world)
        if (len(matrix) != 4 or any(len(row) != 4 or not all(map(isfinite, row)) for row in matrix)
                or matrix[3] != (0., 0., 0., 1.)):
            raise ValueError
    except (TypeError, OverflowError, ValueError) as exc:
        raise ValueError("HEIGHT_INVALID_TRANSFORM") from exc

    # G5 uses object-space lengths. A single similarity cannot compensate for shear.
    basis = tuple(zip(*(row[:3] for row in matrix[:3])))
    unit = length(basis[0])
    if not isfinite(unit) or unit < 1e-12:
        raise ValueError("HEIGHT_INVALID_TRANSFORM")
    if any(abs(dot(a, b) / unit**2 - (i == j)) > 1e-5
           for i, a in enumerate(basis) for j, b in enumerate(basis)):
        raise ValueError("HEIGHT_NON_UNIFORM_TRANSFORM")

    if not source.selected_face_ids:
        raise ValueError("HEIGHT_EMPTY_SELECTION")
    faces = {fid: tuple(source.faces[fid].vertex_ids) for fid in source.selected_face_ids}
    # Keep the common translation separate so a distant object loses no local detail.
    points = {vid: tuple(dot(row, source.vertices[vid].position) for row in matrix[:3])
              for vid in {vid for face in faces.values() for vid in face}}
    if not points or any(not all(map(isfinite, p)) for p in points.values()):
        raise ValueError("HEIGHT_INVALID_GEOMETRY")
    return faces, points, tuple(row[3] for row in matrix[:3]), unit


def _axis(faces, points, mode, up):
    if len(up) != 3 or not all(map(isfinite, up)) or not isfinite(length(up)) or not any(normalize(up)):
        raise ValueError("HEIGHT_INVALID_UP")
    up = normalize(up)
    if mode == "WORLD":
        return up, []
    if mode != "NEAREST":
        raise ValueError("HEIGHT_INVALID_MODE")

    # One vote per physical edge, weighted by its length along the requested
    # axis. Group near-parallel directions, irrespective of winding and edge splits.
    edges = {tuple(sorted((a, b))) for vs in faces.values() for a, b in zip(vs, vs[1:] + vs[:1])}
    groups = defaultdict(list)
    for a, b in sorted(edges):
        delta = subtract(points[b], points[a])
        if dot(delta, up) < 0:
            delta = times(delta, -1)
        direction = normalize(delta)
        if dot(direction, up) >= _SEARCH_CONE:
            groups[tuple(round(x, 3) for x in direction)].append(delta)
    votes = []
    for members in groups.values():
        # A few tapered edges close to a dominant axis should not tilt the other storeys.
        votes.append((fsum(dot(d, up) for d in members), members))
    if not votes:
        return up, ["HEIGHT_AXIS_NO_SUPPORT"]
    votes.sort(key=lambda item: -item[0])
    weight, members = votes[0]
    directions = [(normalize(d), length(d)) for d in members]
    best = normalize(tuple(_median([(d[k], w) for d, w in directions]) for k in range(3)))
    if dot(best, up) < _SEARCH_CONE + 1e-7 or any(
            score >= 0.95 * weight and dot(best, normalize(other[0])) < _PARALLEL for score, other in votes[1:]):
        return up, ["HEIGHT_AXIS_AMBIGUOUS"]
    return best, []


def resolve_height_axis(source: SourceMeshSnapshot, *, mode, matrix_world, up=_UP):
    """Use the same selection-wide direction when choosing a cut before solving."""
    faces, points, _, _ = _geometry(source, matrix_world)
    return _axis(faces, points, mode, up)[0]


def _median(samples):
    remaining = fsum(weight for _, weight in samples) * 0.5
    for value, weight in sorted(samples):
        remaining -= weight
        if remaining <= 0:
            return value
    return value


def _inclined_edges(faces, heights, uv, ratio):
    # A wall can be cut entirely on diagonals. Accept its height gradient only
    # if a rigid rotation alone can describe the height of every corner.
    pts = [(x, y, heights[v]) for fid, vs in faces.items() for (x, y), v in zip(uv[fid], vs)]
    x0, y0, z0 = (fsum(col) / len(pts) for col in zip(*pts))
    if max(abs(z - z0) for x, y, z in pts) <= 1e-6:
        return None
    centred = [(x - x0, y - y0, z - z0) for x, y, z in pts]
    xx, yy, xy, xz, yz = (fsum(pt[i] * pt[j] for pt in centred)
                           for i, j in ((0, 0), (1, 1), (0, 1), (0, 2), (1, 2)))
    det = xx * yy - xy * xy
    if det <= 1e-10 * xx * yy:
        return None
    a, b = (xz * yy - yz * xy) / det, (yz * xx - xz * xy) / det
    size = hypot(a, b)
    if abs(size - ratio) > 1e-4 * ratio:
        return None
    dx, dy = a * ratio / size, b * ratio / size
    if all(abs(dx * x + dy * y - z) <= 1e-4 for x, y, z in centred):
        return dx, dy, z0 - dx * x0 - dy * y0, None
    return None


def _descending_rows(faces, heights, uv, ratio):
    """The sign is known only if successive solved rows have disjoint height ranges."""
    rows = defaultdict(list)
    for fid, vs in faces.items():
        levels = [v for _, v in uv[fid]]
        if len(vs) != 4 or sum(a == b for a, b in zip(levels, levels[1:] + levels[:1])) != 2:
            return False
        if levels[0] == levels[2] or levels[1] == levels[3]:
            return False
        for vid, v in zip(vs, levels):
            rows[v].append(heights[vid])
    order = sorted(rows)
    return (len(order) >= 3
            and min(rows[order[0]]) - max(rows[order[-1]]) >= _SEARCH_CONE * ratio * (order[-1] - order[0])
            and all(min(rows[a]) > max(rows[b]) for a, b in zip(order, order[1:])))


def _descending_cut(source, faces, cuts, heights, uv):
    """Only the selected cut has two sides in this development. Rim cuts have one."""
    sides = defaultdict(list)
    for fid, vs in faces.items():
        for i, edge in enumerate(source.faces[fid].edge_ids):
            if edge in cuts:
                j = (i + 1) % len(vs)
                dz = heights[vs[j]] - heights[vs[i]]
                dv = uv[fid][j][1] - uv[fid][i][1]
                sides[edge].append(dz * dv < 0)
    shared = [pair for pair in sides.values() if len(pair) > 1]
    return shared == [[True, True]]


def _placement(faces, points, heights, uv, ratio, *, profile=False, descending_cut=False):
    # True upright segments are anchors. A small skew in one window opening
    # must not tilt a whole facade: use length-weighted medians, not a mean.
    anchors = []
    for fid, vs in faces.items():
        pts = uv[fid]
        for i, b in enumerate(vs):
            a = vs[i - 1]
            dz = heights[b] - heights[a]
            if not _upright(a, b, points, heights):
                continue
            x, y = pts[i - 1]
            u, v = pts[i]
            size = hypot(u - x, v - y)
            if size > 1e-12:
                sign = 1 if dz > 0 else -1
                anchors.append(((u - x) * sign / size, (v - y) * sign / size, abs(dz), a, b, (x, y), (u, v)))
    if anchors:
        dx, dy = (_median([(r[k], r[2]) for r in anchors]) for k in (0, 1))
        magnitude = hypot(dx, dy)
        if magnitude > 0.5:
            dx, dy = dx * ratio / magnitude, dy * ratio / magnitude
            offset = _median([(heights[vid] - (dx * x + dy * y), weight)
                              for _, _, weight, a, b, p, q in anchors for vid, (x, y) in ((a, p), (b, q))])
            return dx, dy, offset, None

    elif fit := _inclined_edges(faces, heights, uv, ratio):
        return fit

    # A floor has no in-plane height direction. Keep its shape and orientation.
    vs = [vid for face in faces.values() for vid in face]
    values = [v for fid in faces for u, v in uv[fid]]
    datum = (min(heights[v] for v in vs) + max(heights[v] for v in vs)) / 2
    if not anchors and (descending_cut or (profile and _descending_rows(faces, heights, uv, ratio))):
        # A tapered strip can prove its up direction without an isometric
        # height fit. Turn both axes together and keep the centred datum.
        return 0., -ratio, datum + (min(values) + max(values)) * ratio / 2, "HEIGHT_STRIP_TURNED"
    reason = "HEIGHT_DIRECTION_AMBIGUOUS" if anchors else "HEIGHT_NO_UPRIGHT_EDGE"
    return 0., ratio, datum - (min(values) + max(values)) * ratio / 2, reason


def _f32(row):
    try:
        points = tuple(unpack("<ff", pack("<ff", *point)) for point in row)
    except OverflowError as exc:
        raise ValueError("HEIGHT_UV_OUT_OF_RANGE") from exc
    if any(not (isfinite(x) and isfinite(y)) for x, y in points):
        raise ValueError("HEIGHT_UV_OUT_OF_RANGE")
    return points


def _area(row):
    x, y = row[0]
    return fsum((u - x) * (b - y) - (v - y) * (a - x)
                for (u, v), (a, b) in zip(row[1:], row[2:]))


def _edge_keys(faces, before, after):
    # Blender stores float32, even for a chart near a very distant datum.
    # Compare each side to its input so an old degeneracy is not a new failure.
    keys = {}
    for fid, vs in faces.items():
        row, old = after[fid], before[fid]
        area, previous = _area(row), _area(old)
        if not area and previous:
            raise ValueError(f"HEIGHT_UV_AREA_LOST {fid}")
        if area * previous < 0:
            raise ValueError(f"HEIGHT_UV_WINDING_REVERSED {fid}")
        for i, b in enumerate(vs):
            j = i - 1
            if row[j] == row[i] and old[j] != old[i]:
                raise ValueError(f"HEIGHT_UV_EDGE_LOST {fid}")
            m, n = (j, i) if vs[j] < b else (i, j)
            key = vs[m], vs[n], row[m], row[n]
            # A quilt may loop back to a cut of its own. A deterministic
            # similarity cannot split equal inputs, but rounding can join two.
            if keys.setdefault(key, (old[m], old[n])) != (old[m], old[n]):
                raise ValueError(f"HEIGHT_UV_CUT_LOST {fid}")
    return keys.keys()


def _belt_placement(anchors, chart, patches, uv, heights, unit, placement):
    # A cut can give the same source vertex two UVs. Only its named patch counts.
    corners = {(patch, v): None for patch, a, b in anchors for v in (a, b)}
    for fid, vs in chart.items():
        for v, point in zip(vs, uv[fid]):
            key = patches[fid], v
            if key in corners:
                if corners[key] is not None and corners[key] != tuple(point):
                    raise ValueError("BELT_HEIGHT_AMBIGUOUS_CORNER")
                corners[key] = tuple(point)
    if None in corners.values():
        raise ValueError("BELT_HEIGHT_MISSING_CORNER")

    directions, samples = [], []
    for patch, a, b in anchors:
        (x, y), (u, v) = _f32((corners[patch, a], corners[patch, b]))
        dz = heights[b] - heights[a]
        size = hypot(u - x, v - y)
        if abs(dz) <= 1e-9 or size <= 1e-12:
            raise ValueError("BELT_HEIGHT_DEGENERATE")
        sign = 1 if dz > 0 else -1
        directions.append((sign * (u - x) / size, sign * (v - y) / size))
        samples.extend(((x, y, heights[a]), (u, v, heights[b])))

    dx, dy, _, reason = placement
    if not reason:
        if any(dx * x + dy * y <= 0 for x, y in directions):
            raise ValueError("BELT_HEIGHT_CONFLICT")
        return placement
    dx, dy = map(fsum, zip(*directions))
    size = hypot(dx, dy)
    if (reason == "HEIGHT_DIRECTION_AMBIGUOUS" or size <= 1e-12
            or any(dx * x + dy * y < _SEARCH_CONE * size for x, y in directions)):
        raise ValueError("BELT_HEIGHT_AMBIGUOUS_DIRECTION")
    dx, dy = dx * unit / size, dy * unit / size
    offset = fsum(z - dx * x - dy * y for x, y, z in samples) / len(samples)
    return dx, dy, offset, None


def _band_placement(edge_ids, source, chart, uv, points, heights, unit):
    """Fit one unoriented axis to the sewn longitudinal supports, never to a single patch."""
    wanted = set(edge_ids)
    vectors, samples = {}, []
    for fid in chart:
        for i, edge in enumerate(source.faces[fid].edge_ids):
            if edge not in wanted or edge in vectors:
                continue
            vs = chart[fid]
            j = (i + 1) % len(vs)
            a, b = vs[i], vs[j]
            x, y = uv[fid][i]
            u, v = uv[fid][j]
            size = hypot(u - x, v - y)
            if size <= 1e-12:
                raise ValueError("SLOPE_BAND_DEGENERATE")
            delta = subtract(points[b], points[a])
            vectors[edge] = ((u - x) / size, (v - y) / size, delta)
            samples.append((length(delta), (x + u) / 2, (y + v) / 2, (heights[a] + heights[b]) / 2))
    if len(wanted) < 2 or vectors.keys() != wanted:
        raise ValueError("SLOPE_BAND_MISSING_SUPPORT")
    # Opposed slopes have no single uphill sign. Orient the common line by
    # the dominant component of the traverse across the crest.
    dx, dy, _ = vectors[edge_ids[0]]
    traverse = []
    for x, y, delta in vectors.values():
        if abs(dx * y - dy * x) > AXIS_PARALLEL_TOLERANCE:
            raise ValueError("SLOPE_BAND_DIVERGENT_AXES")
        traverse.append(times(delta, 1 if dx * x + dy * y > 0 else -1))
    direction = max(map(fsum, zip(*traverse)), key=abs)
    if not direction:
        raise ValueError("SLOPE_BAND_NO_TRAVERSE")
    factor = unit if direction > 0 else -unit
    dx, dy = dx * factor, dy * factor
    # Integrate the residual along each support, independent of tessellation.
    offset = fsum(w * (z - dx * x - dy * y) for w, x, y, z in samples) / fsum(s[0] for s in samples)
    return dx, dy, offset, "SLOPE_BAND_ALIGNED"


def _profile_levels(result, heights):
    """One height datum only where the entire band agrees on the order of its rows."""
    families = defaultdict(dict)
    for snapshot in getattr(result, "constraints", ()):
        if getattr(snapshot, "profile_rows", None):
            family, rows = snapshot.profile_rows
            families[family][snapshot.island_id] = rows
    levels = {}
    for panels in families.values():
        # A chart excluded by an existing guide leaves an open rim.
        if {rows[0][0] for rows in panels.values()} != {rows[0][-1] for rows in panels.values()}:
            continue
        ranges = []
        for parts in zip(*panels.values()):
            zs = [heights[v] for row in parts for v in row]
            ranges.append((min(zs), max(zs)))
        sign = 1 if ranges[0] < ranges[-1] else -1
        ordered = ranges[::sign]
        if all(a[1] < b[0] for a, b in zip(ordered, ordered[1:])):
            centre = (ordered[0][0] + ordered[-1][1]) / 2
            for island, rows in panels.items():
                levels[island] = rows[0], rows[-1], sign, centre
    return levels


def _profile_placement(level, chart, uv, unit):
    # Turn the chart as a whole. The two rail chords establish the tangent,
    # independently of which upright end segments survived the fill.
    first, last, sign, centre = level
    sites = {v: p for f, vs in chart.items() for v, p in zip(vs, uv[f])}
    (a, b), (c, d) = ((sites[row[0]], sites[row[-1]]) for row in (first, last))
    x, y = ((end - start) + (other_end - other_start)
            for start, end, other_start, other_end in zip(a, b, c, d))
    span = hypot(x, y)
    if not span:
        raise ValueError("HEIGHT_PROFILE_DEGENERATE")
    dx, dy = -sign * unit * y / span, sign * unit * x / span
    offset = centre - fsum(dx * u + dy * v for u, v in (a, b, c, d)) / 4
    return dx, dy, offset, None


def _wall_scales(chart, placed, heights, scale, patch_by_face, pinned):
    """Measure signed V per requested unit at the actual anchors of each wall."""
    samples = defaultdict(set)
    for fid, vertices in chart.items():
        patch = patch_by_face[fid]
        points = samples[patch]
        for vid, (_, v) in zip(vertices, placed[fid]):
            if (patch, vid) in pinned:
                points.add((heights[vid] * scale, v))
    ratios = {}
    for patch, points in samples.items():
        if not points:
            raise ValueError(f"WALL_BELT_NO_ANCHORS {patch}")
        centre = fsum(z for z, v in points) / len(points)
        spread = fsum((z - centre)**2 for z, v in points)
        if not spread:
            raise ValueError(f"WALL_BELT_NO_RISE {patch}")
        mean = fsum(v for z, v in points) / len(points)
        ratios[patch] = fsum((z - centre) * (v - mean) for z, v in points) / spread
    return ratios


def make_height_layout(source: SourceMeshSnapshot, result: SolveResult, *, mode="OFF", matrix_world, scale=1., up=_UP,
                       belt_anchors=(), band_axes=None, wall_islands=()):
    """Return a post-unwrap layout callback. The datum includes the full source selection even for a local cut."""
    if mode == "OFF":
        return None
    if not isfinite(scale) or scale <= 0:
        raise ValueError("HEIGHT_INVALID_SCALE")
    faces, points, translation, unit = _geometry(source, matrix_world)
    axis, messages = _axis(faces, points, mode, up)
    if belt_anchors and messages:
        raise ValueError(f"BELT_HEIGHT_AXIS {messages[0]}")
    base = min(dot(axis, p) for p in points.values())
    heights = {vid: dot(axis, p) - base for vid, p in points.items()}
    profiles = _profile_levels(result, heights) if not messages else {}
    frames = {s.island_id: s.frame for s in getattr(result, "constraints", ())}
    charts = defaultdict(dict)
    for fid, patch in result.patch_by_source_face.items():
        charts[result.assembly.island_by_patch_id[patch]][fid] = faces[fid]
    pinned = {(p.patch_id, p.source_vertex_id) for p in result.vertices
              if p.island_id in wall_islands and p.pinned} if wall_islands else set()
    target = None
    if belt_anchors:
        try:
            target, = {result.assembly.island_by_patch_id[p] for p, a, b in belt_anchors}
            if (target not in charts or len(belt_anchors) != 4
                    or len({frozenset((a, b)) for p, a, b in belt_anchors}) != 4):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("BELT_HEIGHT_INVALID_ANCHORS") from exc

    def layout(uv):
        raw = uv
        try:
            if (uv.keys() != result.patch_by_source_face.keys()
                    or any(len(pts) != len(faces[fid]) for fid, pts in uv.items())):
                raise ValueError("HEIGHT_INVALID_UV_SCOPE")
            uv = {fid: _f32(row) for fid, row in uv.items()}
        except (ValueError, TypeError, StructError) as exc:
            if belt_anchors:
                raise ValueError("BELT_HEIGHT_INVALID_UV") from exc
            raise
        output, notes, occupied, diagnostics = {}, {}, set(), list(messages)
        aligned, worst = 0, 0.
        for cid, chart in sorted(charts.items()):
            frame = frames.get(cid)
            descending = frame == DEVELOPED_FRAME and _descending_cut(
                source, chart, result.uv_cut_source_edge_ids, heights, uv
            )
            if band_axes and cid in band_axes:
                placement = _band_placement(band_axes[cid], source, chart, uv, points, heights, unit)
            elif cid in profiles and cid != target:
                placement = _profile_placement(profiles[cid], chart, uv, unit)
            else:
                placement = _placement(chart, points, heights, uv, unit,
                                       profile=frame == "STRIP", descending_cut=descending)
            transferred = False
            if belt_anchors and cid == target:
                transferred = placement[3] is not None
                placement = _belt_placement(belt_anchors, chart, result.patch_by_source_face, raw,
                                            heights, unit, placement)
            dx, dy, offset, reason = placement
            left = min(dy * x - dx * y for fid in chart for x, y in uv[fid])
            # Independent storeys share U=0. Offset a chart only if otherwise
            # the two sides of a cut would become the same edge in Blender.
            for trial in range(len(occupied) + 1):
                shift = trial / 1024
                placed = {fid: _f32(((dy * x - dx * y - left) * scale + shift,
                                      (dx * x + dy * y + offset) * scale) for x, y in uv[fid])
                          for fid in chart}
                keys = _edge_keys(chart, uv, placed)
                if not occupied.intersection(keys):
                    break
            else:
                raise ValueError("HEIGHT_CUT_COLLISION")
            occupied.update(keys)
            output.update(placed)
            error = None
            if reason:
                diagnostics.append(f"{reason} {cid}")
            else:
                aligned += 1
                error = max(abs(v - heights[vid] * scale) for fid, vs in chart.items()
                            for vid, (_, v) in zip(vs, placed[fid]))
                worst = max(worst, error)
                if error > 1e-3 * scale:
                    diagnostics.append(f"HEIGHT_RESIDUAL {cid} {error:.6g}")
            notes[cid] = dict(aligned=not reason, max_error=error, shift_u=shift, reason=reason)
            if cid in wall_islands:
                notes[cid]["wall_scales"] = _wall_scales(chart, placed, heights, scale, result.patch_by_source_face, pinned)
            if cid in profiles and cid != target and not (band_axes and cid in band_axes):
                notes[cid]["profile_aligned"] = True
            if transferred:
                notes[cid]["belt_aligned"] = True
        return output, dict(mode=mode, axis=axis, origin=base + dot(axis, translation), scale=scale, aligned=aligned,
                            unsupported=len(charts) - aligned, max_error=worst, diagnostics=diagnostics, charts=notes)

    support = frozenset(
        (fid, (i - 1) % len(vs), i) for fid, vs in faces.items() for i, b in enumerate(vs)
        if _upright(vs[i - 1], b, points, heights)
    )
    return HeightLayout(layout, support)

