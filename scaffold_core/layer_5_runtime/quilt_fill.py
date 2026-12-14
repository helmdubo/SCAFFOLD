"""
Layer: 5 - Runtime

Rules:
- Refine one already stitched chart at a time in the skeleton frame.
- Resolve each site by patch and occurrence. Blender's actual continuous
  edges determine the sharing of variables, never coincident points.
- Compare with the original fill after layout and float32 conversion.
  A rejected trial never reaches the UV writer.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from math import dist, hypot
from struct import Struct

from scaffold_core.layer_5_runtime.axis_solve import RESIDUAL_TOLERANCE, RESIDUAL_TOLERANCE_PER_SPAN
from scaffold_core.layer_5_runtime.conformal import solve_conformal
from scaffold_core.layer_5_runtime.uv_quality import measure_uv_quality, uv_sites

_F32 = Struct("ff")


def _stored(pair):
    return _F32.unpack(_F32.pack(*pair))


def _groups(snapshot, sites, triangles, protected=None, spans=None):
    groups = [set(), set()]
    paths, starts, released = set(), {}, []
    # Three vertices of a tessellation triangle cannot share one coordinate.
    # Release only the automatic intermediate stations of a conflicting run.
    incident = defaultdict(list)
    for tri in triangles:
        for i in tri:
            incident[i].append(tri)
    for run in snapshot.runs:
        if run.kind not in ("SHARED_A", "SHARED_B"):
            continue
        axis = int(run.kind == "SHARED_B")
        line = tuple(sites.get((s.patch_id, s.vertex_id)) if s else None
                     for s in (run.start, *run.stations, run.end))
        if None in line or len(set(line)) < len(line):
            continue
        starts[run.run_id] = line[0]
        if len(line) > 2:
            ids = set(line)
            if any(ids.issuperset(tri) for i in line for tri in incident[i]):
                released.append(run.run_id)
                line = line[0], line[-1]
        if spans is not None and len(line) == len(run.stations) + 2:
            target = run.delta_a if axis else run.delta_b
            if target is not None and run.line_id is not None:
                fractions = (0., *(s.fraction for s in run.stations), 1.)
                for i, j, x, y in zip(line, line[1:], fractions, fractions[1:]):
                    step = target * (y - x)
                    spans[1 - axis][i, j].add((run.line_id, step))
                    spans[1 - axis][j, i].add((run.line_id, -step))
        path = min(line, line[::-1])
        groups[axis].add(path)
        paths.add(path)
    for axis, rows in enumerate((snapshot.rows_a, snapshot.rows_b)):
        for row in rows:
            a = starts.get(row.run_id)
            b = sites.get((row.patch_id, row.vertex_id))
            if a is None or b is None:
                return None
            if a != b:
                groups[axis].add((a, b))
                if protected is not None:
                    protected.add(tuple(sorted((a, b))))
    return sorted(groups[0]), sorted(groups[1]), sorted(paths), released


def _slope_anchors(xyz, faces, uv, groups, spans, protected):
    """Close unequal row targets from a square support. Continue only on
    the same two signed rows across complete UV edges up to the cut.
    """
    anchors, slopes = {}, []
    for axis, lines in enumerate(groups):
        auto = {line for line in lines if len(line) == 2} - protected
        rows = spans[axis]
        if not auto or not rows:
            continue
        starts, links = [], {}
        for face in faces:
            if len(face) != 4:
                continue
            for i in range(4):
                a, b, c, d = face[i:] + face[:i]
                if len(rows.get((a, d), ())) != 1 or len(rows.get((b, c), ())) != 1:
                    continue
                (first, x), = rows[a, d]
                (second, y), = rows[b, c]
                if first == second or x * y <= 0:
                    continue
                h, leg = dist(xyz[a], xyz[b]), dist(xyz[c], xyz[d])
                span = max(h, leg, abs(x), abs(y))
                tolerance = RESIDUAL_TOLERANCE * span
                key = a, b, first, second
                if abs(x - y) <= RESIDUAL_TOLERANCE_PER_SPAN * span:
                    links[key] = d, c, x, y
                # The support and both diagonals must agree with a right
                # trapezoid. A length difference by itself proves no angle.
                elif (leg > h + tolerance and abs(hypot(h, x - y) - leg) <= tolerance
                      and abs(hypot(h, x) - dist(xyz[b], xyz[d])) <= tolerance
                      and abs(hypot(h, y) - dist(xyz[a], xyz[c])) <= tolerance):
                    starts.append((key, (d, c, x, y)))
        proposals = []
        for (a, b, first, second), step in starts:
            offsets, free = {a: 0., b: 0.}, []
            while step:
                d, c, x, y = step
                edge = tuple(sorted((d, c)))
                if edge not in auto or c in offsets or d in offsets:
                    break
                offsets[d], offsets[c] = offsets[a] + x, offsets[b] + y
                free.append((d, c))
                a, b = d, c
                step = links.get((a, b, first, second))
            else:
                proposals.append((offsets, free))
        # Two roots claiming the same site do not determine one continuation.
        claims = Counter(i for offsets, _ in proposals for i in offsets)
        for offsets, free in proposals:
            if any(claims[i] != 1 for i in offsets):
                continue
            shift = sum(uv[i][axis] - dx for i, dx in offsets.items()) / len(offsets)
            for i, dx in offsets.items():
                anchors.setdefault(i, [None, None])[axis] = shift + dx
            for d, c in free:
                lines.remove(tuple(sorted((d, c))))
                slopes.append((axis, d, c, offsets[c] - offsets[d]))
    return anchors, slopes


def _score(xyz, triangles, uv):
    return measure_uv_quality(
        (0, i, tuple(xyz[j] for j in tri), tuple(uv[j] for j in tri))
        for i, tri in enumerate(triangles)
    )[0]


def _flips(uv, triangles):
    for i, tri in enumerate(triangles):
        (a, b), (u, v), (x, y) = (uv[j] for j in tri)
        if (u - a) * (y - b) < (v - b) * (x - a):
            yield i


def _improved(before, after):
    if after.source_degenerate or after.flipped or after.collapsed:
        return False
    if after.overlaps and not (after.overlaps < before.overlaps and
                               after.invalid_faces <= before.invalid_faces):
        return False
    if not before.valid and after.valid:
        return True
    return (after.stretch_max <= before.stretch_max * 1.001 and
            after.stretch_p95 <= before.stretch_p95 * 1.001)


def _profile(snapshot, xyz, triangles, uv, sites, faces, marks):
    """Use the two existing rails as the limits of a regular quad lattice."""
    from scaffold_core.layer_5_runtime.uv_quality import strip_grid

    groups = _groups(snapshot, sites, triangles)
    if not groups:
        return None, "UNRESOLVED_ROW"
    rails = {tuple(sorted(pair)) for row in groups[1] for pair in zip(row, row[1:])}
    rows = strip_grid(faces, rails)
    if not rows:
        return None, "INCOMPLETE_GRID"
    columns = tuple(zip(*rows))
    # Bias neither side when the middle runs through a face rather than a line.
    guides = [columns[0], columns[-1]]
    if len(columns) % 2:
        guides.append(columns[len(columns) // 2])
    solved = solve_conformal(xyz, triangles, uv, equal_u=guides, equal_v=rows,
                             ordered=(*rows, *columns), density=1.)
    if solved.reason:
        return None, solved.reason
    stored = tuple(map(_stored, solved.uv))
    if not _improved(_score(xyz, triangles, uv), _score(xyz, triangles, stored)):
        return None, "QUALITY"
    for line in (*rows, *guides):
        marks.update(tuple(sorted(pair)) for pair in zip(line, line[1:]))
    return stored, f"SLIDING_GRID {len(rows)} rows, {len(guides)} guides"


def _reverse_runs(snapshot, sites):
    """Two consecutive steps on the same line cannot leave a site in the same direction."""
    ends = defaultdict(dict)
    for run in snapshot.runs:
        if run.kind not in ("SHARED_A", "SHARED_B") or not run.line_id or run.issues or run.unmeasured:
            continue
        if run.kind == "SHARED_A":
            delta = run.delta_b if run.delta_b_available else None
        else:
            delta = run.delta_a if run.delta_a_available else None
        if not delta:
            continue
        a, b = (sites.get((point.patch_id, point.vertex_id)) for point in (run.start, run.end))
        if a is None or b is None or a == b:
            continue
        for site, peer, step in ((a, b, delta), (b, a, -delta)):
            ends[run.start.patch_id, run.line_id, run.kind, site, step > 0][run.run_id] = peer
    return {key for group in ends.values() if len(set(group.values())) > 1 for key in group}


def _trial(snapshot, xyz, triangles, uv, sites, guides, supported, faces):
    protected = set(guides)
    spans = (defaultdict(set), defaultdict(set)) if snapshot.frame == "FRAME_FREE" else None
    groups = _groups(snapshot, sites, triangles, protected, spans)
    if groups is None:
        return None, "UNRESOLVED_ROW"
    u, v, paths, released = groups
    base = _score(xyz, triangles, uv)
    if base.source_degenerate:
        return None, "SOURCE_DEGENERATE"
    anchors, slopes = _slope_anchors(xyz, faces, uv, (u, v), spans, protected) if spans else ({}, ())
    # A valid free chart with no solved direction may have arbitrary
    # orientation. Its raw A/B names cannot fix a direction in this frame.
    if base.valid and (not supported or not slopes and not any(
            abs(uv[i][a] - uv[g[0]][a]) > 1.e-5
            for a, lines in enumerate((u, v)) for g in lines for i in g)):
        return None, "UNCHANGED"
    # An isolated inversion with an otherwise satisfied skeleton needs no
    # change of gauge. Hold its surroundings fixed during the local step.
    bad = tuple(_flips(uv, triangles))
    if bad and not slopes and not base.collapsed:
        free = {i for k in bad for i in triangles[k]}
        if not any(i in free for line in u + v for i in line):
            # The entire graph of shared coordinates is fixed here, down to
            # Blender rounding. Reimposing those equations on hard pins would
            # turn harmless float32 differences into conflicting anchors.
            local = solve_conformal(xyz, triangles, uv, density=1., shape_faces=bad,
                                     anchors={i: p for i, p in enumerate(uv) if i not in free},
                                     shape_steps=4, shape_weight=12., proximity=0.01)
            if not local.reason:
                placed = tuple(map(_stored, local.uv))
                if _improved(base, _score(xyz, triangles, placed)):
                    return placed, "LOCAL"
    if not (u or v):
        return None, "NO_AXES"
    if guides:
        # Choose the common axis once for the chart. Never rotate a single
        # patch independently of the connected skeleton.
        axis = min((0, 1), key=lambda k: sum(abs(uv[i][k] - uv[j][k]) for i, j in guides))
        (u, v)[axis].extend(guides)
    solved = solve_conformal(xyz, triangles, uv, equal_u=u, equal_v=v, ordered=paths, density=1., anchors=anchors)
    if solved.reason:
        return None, solved.reason
    placed = tuple(map(_stored, solved.uv))
    if any((placed[c][axis] - placed[d][axis]) * step <= 0 for axis, d, c, step in slopes):
        return None, "SLOPE_LOST"
    if not _improved(base, _score(xyz, triangles, placed)):
        return None, "QUALITY"
    if slopes:
        return placed, f"SLIDING_SLOPES {len(slopes)}"
    return placed, "SLIDING" if not released else f"SLIDING_RELEASED {len(released)}"


def refine_quilts(result, faces, xyz, triangles, uv, layout, *, strip_rows=False, assignments=None):
    """Faces and triangle corners use source face IDs and polygon-local indices."""
    charts, uses = defaultdict(list), defaultdict(list)
    for f, vs in faces.items():
        island = result.assembly.island_by_patch_id[result.patch_by_source_face[f]]
        charts[island].append(f)
        for k, b in enumerate(vs):
            a = vs[k - 1]
            uses[min(a, b), max(a, b)].append(island)
    unsafe = {island for sides in uses.values() if len(sides) > 2 for island in sides}
    support = defaultdict(list)
    for f, i, j in getattr(layout, "axis_edges", ()):
        support[f].append((i, j))
    original, base_info = layout(uv) if layout else (uv, {})
    supported = {p.island_id for p in result.vertices if p.pinned}
    trial, diagnostics, checks = dict(uv), {}, {}
    conflicts = {s.island_id for s in getattr(result, "skeletons", ()) if s.rail_frame_conflicts}
    marked = []
    for snapshot in result.constraints:
        island = snapshot.island_id
        if island in unsafe:
            diagnostics[island] = "NONMANIFOLD"
            continue
        if snapshot.frame == "LADDER" or snapshot.ladder_ties or getattr(snapshot, "profile_grid_pinned", False):
            continue
        profile = snapshot.frame == "STRIP"
        if profile and (not strip_rows or not any(run.kind == "FREE" for run in snapshot.runs)):
            continue
        fs = charts[island]
        corners = [(f, i) for f in fs for i in range(len(faces[f]))]
        flat = [uv[f][i] for f, i in corners]
        ids = uv_sites([faces[f] for f in fs], flat)
        reps = sorted(set(ids))
        dense = {n: j for j, n in enumerate(reps)}
        index = {key: dense[n] for key, n in zip(corners, ids)}
        sites = {}
        for (f, i), j in index.items():
            vid = result.vertex_by_face_corner.get((f, f"v{faces[f][i]}"))
            if vid is not None:
                key = result.patch_by_source_face[f], vid
                if sites.setdefault(key, j) != j:
                    sites[key] = None
        points = [xyz[faces[f][i]] for f, i in (corners[n] for n in reps)]
        tris = [tuple(index[f, i] for i in triplet) for f in fs for triplet in triangles[f]]
        if not tris or len(tris) != len(corners) - 2 * len(fs):
            diagnostics[island] = "INCOMPLETE_TESSELLATION"
            continue
        guides = sorted({tuple(sorted((index[f, i], index[f, j]))) for f in fs for i, j in support[f]})
        try:
            initial = [flat[n] for n in reps]
            polygons = tuple(tuple(index[f, i] for i in range(len(faces[f]))) for f in fs)
            if profile:
                guides = set()
                candidate, reason = _profile(snapshot, points, tris, initial, sites, polygons, guides)
                for f, ring in zip(fs, polygons):
                    for i, a in enumerate(ring):
                        j = (i + 1) % len(ring)
                        if tuple(sorted((a, ring[j]))) in guides:
                            marked.append((f, i, j))
            else:
                candidate, reason = _trial(snapshot, points, tris, initial, sites, guides, island in supported, polygons)
                # The frame and the ordered rail disagree. A reversal only
                # licenses a retry when the current UV actually folds over.
                if (candidate is None and island in conflicts and snapshot.frame == "UNFOLDED"
                        and not guides and not snapshot.rows_a and not snapshot.rows_b
                        and next(_flips(initial, tris), None) is not None):
                    blocked = _reverse_runs(snapshot, sites)
                    if blocked:
                        relaxed = replace(snapshot, runs=tuple(r for r in snapshot.runs if r.run_id not in blocked))
                        candidate, reason = _trial(relaxed, points, tris, initial, sites, guides,
                                                   island in supported, polygons)
                        reason += f" RAIL_REVERSAL_RELEASED {len(blocked)}"
        except OverflowError:
            candidate, reason = None, "FLOAT32_OVERFLOW"
        if reason != "UNCHANGED":
            diagnostics[island] = reason
        if candidate is None:
            continue
        checks[island] = points, tris, [corners[n] for n in reps]
        for f in fs:
            trial[f] = tuple(candidate[index[f, i]] for i in range(len(faces[f])))

    def fallback(reason):
        diagnostics.update(dict.fromkeys(checks, reason))
        return original, base_info, diagnostics

    if not checks:
        return original, base_info, diagnostics
    try:
        output, info = layout(trial) if layout else (trial, {})
    except ValueError as exc:
        return fallback(f"LAYOUT_REFUSED {exc}")
    for island, (points, tris, coords) in checks.items():
        before, after = (_score(points, tris, [data[f][i] for f, i in coords]) for data in (original, output))
        if not _improved(before, after):
            return fallback("STORED_QUALITY")
    shape = list(faces.values())
    if uv_sites(shape, [p for f in faces for p in original[f]]) != uv_sites(shape, [p for f in faces for p in output[f]]):
        return fallback("CUT_CHANGED")
    # A layout may rotate the entire chart. Only emit actual U/V constraints
    # in its final frame. Never infer a guide from coincident UVs alone.
    if assignments is not None:
        for f, i, j in marked:
            a, b = output[f][i], output[f][j]
            if a[0] == b[0] or a[1] == b[1]:
                assignments.append((int(f[1:]), i, "U" if a[0] == b[0] else "V"))
    return output, info, diagnostics
