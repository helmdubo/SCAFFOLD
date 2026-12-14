"""
Layer: 5 - Runtime

Rules:
- Measure the supplied loop tessellation after unwrap, without changing UVs.
- Winding follows source loop order. Even a wholly mirrored chart is flipped.
- Check intersections inside each island, including pairs from the same face.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import hypot, isfinite, ulp
from typing import Iterable

from scaffold_core.layer_2_geometry.measures import cross, dot, length, subtract
from scaffold_core.layer_5_runtime.islands import _triangles_overlap

_Id = int | str
_XYZ = tuple[float, float, float]
_UV = tuple[float, float]
_Triangle = tuple[_Id, _Id, tuple[_XYZ, _XYZ, _XYZ], tuple[_UV, _UV, _UV]]
_RELATIVE_EPS = 1e-12


def uv_sites(faces, uv):
    """Flat corner representatives. Only a continuous two-sided edge joins fans."""
    parent = list(range(len(uv)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    uses = defaultdict(list)
    offset = 0
    for face in faces:
        for k, a in enumerate(face):
            b = face[k - 1]
            i, j = offset + k, offset + (k - 1) % len(face)
            if a != b:
                uses[min(a, b), max(a, b)].append((i, j) if a < b else (j, i))
        offset += len(face)
    if offset != len(uv):
        raise ValueError("UV_SITE_CORNER_COUNT")
    for sides in uses.values():
        if len(sides) != 2:
            continue
        (a, b), (c, d) = sides
        if tuple(uv[a]) == tuple(uv[c]) and tuple(uv[b]) == tuple(uv[d]):
            for i, j in ((a, c), (b, d)):
                x, y = root(i), root(j)
                parent[max(x, y)] = min(x, y)
    return tuple(root(i) for i in range(len(parent)))


def strip_grid(faces, rails) -> tuple[tuple[int, ...], ...]:
    """Prove a complete quad grid between two supplied boundary rails.

    Rows follow the first rail's face winding. A cell between (a, b) and
    (d, c) therefore has cycle (a, b, c, d). No tessellation edges enter.
    """
    width, odd = divmod(len(rails), 2)
    if odd or not width or not faces or len(faces) % width:
        return ()
    across = {}
    for face in faces:
        if len(face) != 4 or len(set(face)) != 4:
            return ()
        for i, a in enumerate(face):
            edge = a, face[(i + 1) % 4]
            if edge in across:
                return ()
            across[edge] = face[i - 1], face[i - 2]

    along = {}
    for a, b in rails:
        if ((a, b) in across) == ((b, a) in across):
            return ()  # missing edge or interior edge
        if (b, a) in across:
            a, b = b, a
        if a in along:
            return ()
        along[a] = b
    heads = along.keys() - set(along.values())
    if len(heads) != 2:
        return ()
    first = [min(heads)]
    for _ in range(width):
        if first[-1] not in along:
            return ()
        first.append(along.pop(first[-1]))

    rows = [tuple(first)]
    seen = set(first)
    if len(seen) != len(first):
        return ()
    for _ in range(len(faces) // width):
        row = []
        for edge in zip(rows[-1], rows[-1][1:]):
            if edge not in across:
                return ()
            a, b = across[edge]
            if row and row[-1] != a:
                return ()
            if not row:
                row.append(a)
            row.append(b)
        if len(set(row)) != len(row) or seen.intersection(row):
            return ()
        seen.update(row)
        rows.append(tuple(row))
    if along != dict(zip(rows[-1][1:], rows[-1])):
        return ()
    return tuple(rows)


def _p95(stretches):
    return stretches[int(0.95 * len(stretches))] if stretches else 0.0


@dataclass(frozen=True)
class IslandQuality:
    triangle_count: int
    source_degenerate: int
    flipped: int
    collapsed: int
    overlaps: int
    invalid_faces: frozenset[_Id]
    stretch_p95: float
    stretch_max: float
    stretches: tuple[float, ...] = field(repr=False, compare=False, default=())
    overlap_pairs: frozenset[frozenset[_Id]] = field(repr=False, compare=False, default=frozenset())

    def improves_wall(self, previous: Iterable[IslandQuality]) -> bool:
        """Only overlaps within a patch of this very fill may survive refinement."""
        parts = tuple(previous)
        if (self.source_degenerate or self.flipped or self.collapsed
                or self.triangle_count != sum(p.triangle_count for p in parts)):
            return False
        if self.valid:
            return True
        # Per-patch measurement excludes cross-patch pairs even when they
        # already overlapped in the raw Conformal fill of this quilt.
        return bool(self.overlap_pairs and self.overlaps < sum(p.overlaps for p in parts)
                    and self.overlap_pairs <= frozenset().union(*(p.overlap_pairs for p in parts))
                    and all(len(p.stretches) == p.triangle_count for p in parts)
                    and self.stretch_p95 <= _p95(sorted(s for p in parts for s in p.stretches)))

    def combined_stretch_p95(self, other: IslandQuality) -> float:
        if any(not q.stretches or len(q.stretches) != q.triangle_count for q in (self, other)):
            raise ValueError("INCOMPLETE_STRETCH_SAMPLES")
        return _p95(sorted(self.stretches + other.stretches))

    @property
    def valid(self) -> bool:
        return not self.invalid_faces


def measure_uv_quality(triangles: Iterable[_Triangle], *, track_pairs=False) -> dict[_Id, IslandQuality]:
    """Rows are (island id, face UID, three XYZ, three UV) in matching loop order.

    Stretch is sigma_max / sigma_min for nondegenerate maps (1 for a similarity,
    0 when no samples). Overlaps count triangle pairs, including containment.
    """
    islands = defaultdict(list)
    for island, face, xyz, uv in triangles:
        if len(xyz) != 3 or len(uv) != 3 or any(
            len(p) != size or not all(map(isfinite, p))
            for group, size in ((xyz, 3), (uv, 2)) for p in group
        ):
            raise ValueError(f"Invalid loop triangle coordinates on face {face} of island {island}")
        islands[island].append((face, xyz, uv))
    return {island: _measure(rows, track_pairs) for island, rows in islands.items()}


def _measure(rows, track_pairs) -> IslandQuality:
    source_degenerate = flipped = collapsed = 0
    invalid = set()
    stretches, boxes = [], []
    for face, xyz, uv in rows:
        x, y = subtract(xyz[1], xyz[0]), subtract(xyz[2], xyz[0])
        area = length(cross(x, y))
        z = subtract(xyz[2], xyz[1])
        if area <= _RELATIVE_EPS * max(dot(x, x), dot(y, y), dot(z, z)):
            source_degenerate += 1
            continue
        u, v = zip(*uv)
        a, b = u[1] - u[0], v[1] - v[0]
        c, d = u[2] - u[0], v[2] - v[0]
        signed = a * d - b * c
        edges = hypot(a, b), hypot(c, d), hypot(a - c, b - d)
        if abs(signed) <= _RELATIVE_EPS * max(edges) ** 2:
            collapsed += 1
            invalid.add(face)
            continue
        if signed < 0:
            flipped += 1
            invalid.add(face)
        # Jacobian in an orthonormal source frame aligned with the first edge.
        # sigma_max * sigma_min = |det J|, avoiding subtraction of near equals.
        base = length(x)
        projection, height = dot(x, y) / base, area / base
        a, b = a / base, b / base
        c, d = (c - a * projection) / height, (d - b * projection) / height
        sigma = (hypot(a + d, b - c) + hypot(a - d, b + c)) / 2
        stretches.append(max(1.0, sigma * sigma * area / abs(signed)))
        boxes.append(((min(u), max(u)), (min(v), max(v)), face, uv, min(edges)))

    pairs = set()
    overlaps = 0
    for first, second in _overlapping_faces(boxes):
        overlaps += 1
        if track_pairs:
            pairs.add(frozenset((first, second)))
        invalid.update((first, second))
    stretches.sort()
    return IslandQuality(
        len(rows), source_degenerate, flipped, collapsed, overlaps, frozenset(invalid),
        _p95(stretches), stretches[-1] if stretches else 0.0, tuple(stretches), frozenset(pairs),
    )


def _overlapping_faces(boxes):
    if len(boxes) < 2:
        return

    # Sweep the axis on which the triangles occupy the least relative space.
    def coverage(axis):
        spans = [box[axis] for box in boxes]
        return sum(b - a for a, b in spans) / (max(b for _, b in spans) - min(a for a, _ in spans))

    axis = min((0, 1), key=coverage)
    boxes.sort(key=lambda box: box[axis][0])
    for i, first in enumerate(boxes):
        low, high = first[1 - axis]
        for j in range(i + 1, len(boxes)):
            second = boxes[j]
            if second[axis][0] >= first[axis][1]:
                break
            if second[1 - axis][0] >= high or second[1 - axis][1] <= low:
                continue
            # The shared SAT uses an absolute edge epsilon. Work in units of
            # the shorter edge so its result is independent of the UV scale.
            size = min(first[4], second[4])
            x, y = max(first[0][0], second[0][0]), max(first[1][0], second[1][0])

            def local(points):
                return tuple(((u - x) / size, (v - y) / size) for u, v in points)

            p, q = local(first[3]), local(second[3])
            # A long shared diagonal of thin triangles can project several
            # rounding units apart even though both endpoints match exactly.
            tolerance = max(_RELATIVE_EPS, 8 * ulp(max(abs(t) for point in p + q for t in point)))
            if _triangles_overlap(p, q, tolerance):
                yield first[2], second[2]
