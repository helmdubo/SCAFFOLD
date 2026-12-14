"""
Layer: 5 - Runtime

Rules:
- An existing signed axis segment can continue onto the adjacent internal
  edge of the same planar polygon. Never infer an axis or cross a cut.
- Use the same occurrence and station fraction as pins. Reject the whole
  correction if its component solve or polygon orientation is unsafe.
"""

from dataclasses import replace
from math import dist, isfinite

from scaffold_core.layer_2_geometry.measures import (
    cross, dot, length, max_plane_distance, normalize, polyline_plane_normal, subtract,
)
from scaffold_core.layer_5_runtime.axis_solve import AxisRow, RESIDUAL_TOLERANCE, align_axis_rows, row_groups


def _sites(skeleton, lookups, stations):
    """Run ends take precedence, exactly as for pins. An ambiguous end stays fixed."""

    known = skeleton.axis_a.coordinate_by_node.keys() & skeleton.axis_b.coordinate_by_node.keys()
    sites, ambiguous, locked = {}, set(), set()

    def add(key, weights):
        previous = sites.setdefault(key, weights)
        if previous != weights:
            ambiguous.add(key)
            locked.update(previous)
            locked.update(weights)

    for end, occurrence in skeleton.vertex_by_run_end.items():
        node = skeleton.node_by_run_end[end]
        if node not in known:
            continue
        key = occurrence, str(lookups.evidence_by_id[end[0]].patch_id)
        add(key, {node: 1.0})
    ends = set(sites)
    for station in stations:
        if station is not None:
            key, _, a, b, t = station
            if key not in ends:
                add(key, {a: 1 - t, b: t})
    return {k: v for k, v in sites.items() if k not in ambiguous}, locked


def _extensions(face, edge, internal, positions):
    """Only the immediate neighbours in this polygon, in either winding."""

    i = face.edge_ids.index(edge)
    n = len(face.vertex_ids)
    points = tuple(positions[v] for v in face.vertex_ids)
    direction = normalize(subtract(points[(i + 1) % n], points[i]))
    for j, outer in (((i - 1) % n, (i - 1) % n), ((i + 1) % n, (i + 2) % n)):
        if face.edge_ids[j] not in internal:
            continue
        step = normalize(subtract(points[(j + 1) % n], points[j]))
        if dot(direction, step) > 0 and length(cross(direction, step)) <= RESIDUAL_TOLERANCE:
            yield outer, face.edge_ids[j]


def _candidates(context, skeleton, runs, lookups, sites, corners, diagnostics):
    """Return constraints on a single cross coordinate per row of a patch."""

    boundary = {edge for run in runs for edge in run.source_edge_ids}
    patch_faces = {p: set(context.topology_snapshot.patches[p].source_face_ids) for p in {e.patch_id for e in runs}}
    internal = {
        edge for faces in patch_faces.values() for face_id in faces for edge in context.source_snapshot.faces[face_id].edge_ids
        if edge not in boundary and len(lookups.faces_of_edge[edge]) == 2 and lookups.faces_of_edge[edge] <= faces
    }
    for run in runs:
        role = skeleton.axis_role_by_run[run.id]
        if role not in ("AXIS_A", "AXIS_B") or run.id not in skeleton.orientation_by_run or len(run.source_edge_ids) != 1:
            continue
        edge, = run.source_edge_ids
        sides = lookups.faces_of_edge[edge] & patch_faces[run.patch_id]
        for fid in sorted(sides):
            face = context.source_snapshot.faces[fid]
            outer = tuple(_extensions(face, edge, internal, lookups.position_of_source))
            if not outer:
                continue
            axis = "AXIS_B" if role == "AXIS_A" else "AXIS_A"
            label = f"{skeleton.island_id} {fid} {axis} edge:{edge}"
            points = tuple(lookups.position_of_source[v] for v in face.vertex_ids)
            normal = polyline_plane_normal(points + points[:1])
            if normal is None or max_plane_distance(points, normal) > RESIDUAL_TOLERANCE:
                diagnostics.append(f"ROW_SKIPPED_NONPLANAR {label}")
                continue
            patch = str(run.patch_id)
            keys = [(corners.get((fid, v)), patch) for v in face.vertex_ids]
            if len(sides) != 1 or any(key not in sites for key in keys) or any(
                corners.get((fid, v)) != skeleton.vertex_by_run_end.get((run.id, end))
                for v, end in ((run.start_source_vertex_id, "START"), (run.end_source_vertex_id, "END"))
            ):
                diagnostics.append(f"ROW_SKIPPED_OCCURRENCE {label}")
                continue
            anchor = {skeleton.node_by_run_end[run.id, "START"]: 1.0}
            pairs = [(anchor, sites[keys[i]]) for i, _ in outer]
            records = tuple(
                AxisRow(
                    str(run.id), str(fid), str(edge), str(extension), patch, keys[i][0], str(face.vertex_ids[i]),
                    tuple(left.items()), tuple(sorted(right.items())),
                )
                for (i, extension), (left, right) in zip(outer, pairs)
            )
            yield axis, (label, records), pairs


def _value(axis, weights):
    return sum(w * axis.coordinate_by_node[n] for n, w in weights.items())


def _turn(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _intersects(a, b, c, d):
    for i in (0, 1):
        if max(a[i], b[i]) < min(c[i], d[i]) or max(c[i], d[i]) < min(a[i], b[i]):
            return False
    return _turn(a, b, c) * _turn(a, b, d) <= 0 and _turn(c, d, a) * _turn(c, d, b) <= 0


def _polygon_issue(before, after):
    """A straightened corner is legal, a reversed corner or a new contact is not."""

    def area(points):
        return sum(_turn(points[0], a, b) for a, b in zip(points, points[1:]))

    if area(before) * area(after) <= 0:
        return "FLIP"
    n = len(after)
    for i, b in enumerate(after):
        a, c = after[i - 1], after[(i + 1) % n]
        turn = _turn(a, b, c)
        if abs(turn) <= 1e-9 * dist(a, b) * dist(b, c):
            if dist(a, c) <= max(dist(a, b), dist(b, c)):
                return "COLLAPSE"
        elif _turn(before[i - 1], before[i], before[(i + 1) % n]) * turn < 0:
            return "CORNER"
        for j in range(i + 2, n):
            if (i or j < n - 1) and _intersects(a, b, after[j - 1], after[j]):
                return "INTERSECTION"
    return None


def _validate_move(before, after, frame, drift, polygons):
    moved = set()
    for old, new in ((before.axis_a, after.axis_a), (before.axis_b, after.axis_b)):
        moved.update(n for n, value in old.coordinate_by_node.items() if value != new.coordinate_by_node[n])
    for node in moved:
        axes = (after.axis_a, after.axis_b)
        if any(node not in axis.coordinate_by_node or node not in frame[axis.axis] for axis in axes):
            return "FRAME"
        distance = dist([a.coordinate_by_node[node] for a in axes], [frame[a.axis][node] for a in axes])
        if not isfinite(distance) or distance > drift:
            return "FRAME_DRIFT"
    for polygon in polygons:
        if any(node in moved for weights in polygon for node in weights):
            if len(polygon) > 256:  # Bound pairwise edge tests.
                return "LIMIT"
            issue = _polygon_issue(*[
                [(_value(s.axis_a, w), _value(s.axis_b, w)) for w in polygon] for s in (before, after)
            ])
            if issue:
                return issue
    return None


def align_rows(context, skeleton, runs, lookups, frame, drift, stations, corners, diagnostics):
    sites, locked = _sites(skeleton, lookups, stations)
    rows = list(_candidates(context, skeleton, runs, lookups, sites, corners, diagnostics))
    if not rows:
        return skeleton
    polygons = []
    for patch in sorted({e.patch_id for e in runs}):
        for fid in context.topology_snapshot.patches[patch].source_face_ids:
            polygon = [sites.get((corners.get((fid, v)), str(patch))) for v in context.source_snapshot.faces[fid].vertex_ids]
            if None in polygon:
                # Without all pins, orientation cannot be checked. Keep its supports fixed.
                locked.update(node for weights in polygon if weights for node in weights)
            else:
                polygons.append(polygon)
    result = skeleton
    for attr in ("axis_a", "axis_b"):
        name = getattr(skeleton, attr).axis
        candidates = [(label, pairs) for axis, label, pairs in rows if axis == name]
        if not candidates:
            continue
        accepted = []
        for group in row_groups(skeleton, runs, name, candidates):
            axis = getattr(result, attr)
            pending = []
            for (label, records), pairs in group:
                if all(abs(_value(axis, a) - _value(axis, b)) <= RESIDUAL_TOLERANCE for a, b in pairs):
                    diagnostics.append(f"ROW_ALREADY_ALIGNED {label}")
                    accepted.extend(replace(row, already_aligned=True) for row in records)
                else:
                    pending.append((label, records))
            if not pending:
                continue
            if skeleton.node_frame_mismatches or skeleton.rail_frame_conflicts:
                reason = "FRAME"
            else:
                adjusted, reason = align_axis_rows(
                    axis, runs, skeleton.axis_role_by_run, skeleton.orientation_by_run, skeleton.node_by_run_end,
                    frame[name], drift, [pair for _, pairs in group for pair in pairs], locked,
                )
                if not reason:
                    trial = replace(result, **{attr: adjusted})
                    reason = _validate_move(result, trial, frame, drift, polygons)
                    if not reason:
                        result = trial
            code = f"ROW_SKIPPED_{reason}" if reason else "ROW_ALIGNED"
            diagnostics.extend(f"{code} {label}" for label, _ in pending)
            if not reason:
                accepted.extend(row for _, records in pending for row in records)
        if accepted:
            accepted.sort(key=lambda r: (r.run_id, r.face_id, r.extension_edge_id))
            result = replace(result, **{attr: replace(getattr(result, attr), rows=tuple(accepted))})
    return result
