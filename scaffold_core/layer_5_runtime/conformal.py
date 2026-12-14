"""
Layer: 5 - Runtime

Rules:
- Solve one already cut island. Input indices identify UV sites, not mesh vertices.
- Eliminate per-axis equivalences and hard anchors before solving the shared
  conformal energy. Straight lines can rotate and their stations can slide.
- On failure return the complete input map. The transfer owns the cut and
  overlap checks against the other loops of the Blender mesh.
"""

from __future__ import annotations

from dataclasses import dataclass
from operator import index

try:
    import numpy as np
except ImportError:  # Blender supplies NumPy. Keep the topology pipeline standalone.
    np = None


@dataclass(frozen=True)
class ConformalResult:
    uv: tuple[tuple[float, float], ...]
    reason: str | None = None
    iterations: int = 0
    steps: int = 0


class _Reject(Exception):
    pass


def _indices(values, n):
    ids = tuple(map(index, values))
    if any(i < 0 or i >= n for i in ids):
        raise _Reject("INVALID_INDEX")
    return ids


def _variables(n, equal_u, equal_v, anchors):
    parent = list(range(2 * n))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for axis, groups in enumerate((equal_u, equal_v)):
        for group in groups:
            ids = _indices(group, n)
            for a, b in zip(ids, ids[1:]):
                p, q = root(2 * a + axis), root(2 * b + axis)
                parent[max(p, q)] = min(p, q)
    _, labels = np.unique([root(i) for i in range(2 * n)], return_inverse=True)
    labels = labels.reshape(n, 2)
    pins = np.full(int(labels.max()) + 1, np.nan)
    for i in _indices(anchors, n):
        for label, value in zip(labels[i], anchors[i], strict=True):
            if value is None:
                continue
            if not np.isfinite(value):
                raise _Reject("INVALID_ANCHOR")
            if np.isfinite(pins[label]) and pins[label] != value:
                raise _Reject("ANCHOR_CONFLICT")
            pins[label] = value
    return labels, pins


def _check_gauge(tri, pinned):
    # A similarity is fixed by two distinct points. Propagation across just
    # one shared vertex still leaves the second fan free to rotate and scale.
    neighbors = {}
    groups = list(range(len(tri)))

    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]
            i = groups[i]
        return i

    for i, (a, b, c) in enumerate(tri.tolist()):
        for x, y in ((a, b), (b, c), (c, a)):
            j = neighbors.setdefault((min(x, y), max(x, y)), i)
            groups[root(i)] = root(j)
    if any(root(i) != root(0) for i in range(len(tri))):
        raise _Reject("DISCONNECTED_CHART")
    complete = pinned[np.isfinite(pinned).all(axis=1)]
    if len(np.unique(complete, axis=0)) < 2:
        raise _Reject("MISSING_GAUGE")


def _metric(xyz, tri):
    # Twice the triangle area times the gradients of the three shape functions,
    # in the source frame with edge 0→1 on the first axis.
    a, b, c = xyz[tri].transpose(1, 0, 2)
    ab, ac = b - a, c - a
    area = np.linalg.norm(np.cross(ab, ac), axis=1)
    length = np.linalg.norm(ab, axis=1)
    longest_sq = np.maximum.reduce((length ** 2, np.sum(ac * ac, axis=1), np.sum((b - c) ** 2, axis=1)))
    if np.any(area <= 1.e-12 * longest_sq):
        raise _Reject("DEGENERATE_SOURCE")
    projection = np.sum(ac * ab, axis=1) / length
    height = area / length
    gx = np.stack((-height, height, np.zeros_like(height)), axis=1)
    gy = np.stack((projection - length, -projection, length), axis=1)
    return area, gx, gy


def _polar_targets(x, tri, labels, gx, gy, weights, scale):
    # Closest orientation-preserving similarity of the prescribed scale.
    # The angle follows the current shape, even when a starting triangle is flat.
    p = x[tri]
    du = np.einsum("ij,ijk->ik", gx, p)
    dv = np.einsum("ij,ijk->ik", gy, p)
    a, b = du[:, 0] + dv[:, 1], du[:, 1] - dv[:, 0]
    norm = np.hypot(a, b)
    factor = np.divide(weights * scale, norm, out=np.zeros_like(norm), where=norm > 0)
    cos, sin = (a * factor)[:, None], (b * factor)[:, None]
    rhs = np.stack((gx * cos - gy * sin, gx * sin + gy * cos), axis=2)
    return np.bincount(labels[tri].ravel(), rhs.ravel())


def _system(tri, labels, pins, area, gx, gy, weights, proximity):
    # LSCM normal equations = cotangent Laplacian minus twice signed UV area.
    # Interior area terms cancel. Sum shared variables before extracting the
    # Jacobi diagonal, including off-diagonals folded onto the same class.
    i = labels[tri]
    j = np.roll(i, -1, axis=1)
    cot = -(gx * np.roll(gx, -1, axis=1) + gy * np.roll(gy, -1, axis=1))
    w = np.repeat((cot * ((1 + weights) / area)[:, None])[:, :, None], 2, axis=2)
    cross = np.broadcast_to((-1., 1.), i.shape)
    rows = np.concatenate((i, j, i, j, i, j[:, :, ::-1])).ravel()
    cols = np.concatenate((i, j, j, i, j[:, :, ::-1], i)).ravel()
    values = np.concatenate((w, w, -w, -w, cross, cross)).ravel()
    ids, inverse = np.unique(rows * len(pins) + cols, return_inverse=True)
    row, col = np.divmod(ids, len(pins))
    coefs = np.bincount(inverse, values)
    free = np.isnan(pins)
    counts = np.bincount(labels.ravel())
    diagonal = np.bincount(row, coefs * (row == col), minlength=len(pins)) + proximity * counts
    if np.any(diagonal[free] <= 0):
        raise _Reject("RANK_DEFICIENT")
    scale = np.zeros(len(pins))
    scale[free] = 1 / np.sqrt(diagonal[free])
    rhs = -np.bincount(row, coefs * np.nan_to_num(pins)[col], minlength=len(pins))
    active = (row != col) & free[row] & free[col] & (coefs != 0)
    row, col = row[active], col[active]
    off = coefs[active] * scale[row] * scale[col]

    def multiply(x):
        return x + np.bincount(row, off * x[col], minlength=len(pins))

    return multiply, scale, rhs, counts


def _project_lines(x, straight, labels, scale, fixed, start):
    # For station p between a and b, linearize det(p-a, b-a)=0 in both
    # endpoints. A frozen endpoint direction would turn the line into a guide.
    if not straight:
        return start, lambda v: v
    columns = np.unique(labels[[i for group in straight for i in group]])
    columns = columns[scale[columns] > 0]
    count = sum(len(g) - 2 for g in straight)
    if count * len(columns) > 2_000_000:
        raise _Reject("LINE_SYSTEM_TOO_LARGE")
    mat = np.zeros((count, len(columns)))
    target = np.zeros(count)
    local = np.full(len(scale), -1)
    local[columns] = np.arange(len(columns))
    k = 0
    for group in straight:
        a, b = group[0], group[-1]
        direction = x[b] - x[a]
        length = np.linalg.norm(direction)
        if length < 1.e-12:
            raise _Reject("DEGENERATE_LINE")
        t = direction / length
        normal = (-t[1], t[0])
        for mid in group[1:-1]:
            ratio = (x[mid] - x[a]) @ t / length
            for point, weight in ((a, ratio - 1), (b, -ratio), (mid, 1.)):
                for label, factor in zip(labels[point], normal):
                    target[k] -= fixed[label] * weight * factor
                    if scale[label]:
                        mat[k, local[label]] += scale[label] * weight * factor
            k += 1
    u, s, vh = np.linalg.svd(mat, full_matrices=False)
    rank = int(np.count_nonzero(s > 1.e-11))
    basis = vh[:rank]
    particular = basis.T @ ((u[:, :rank].T @ target) / s[:rank])
    if np.max(np.abs(mat @ particular - target)) > 1.e-9:
        raise _Reject("LINE_CONFLICT")

    def project(v):
        out = v.copy()
        out[columns] -= basis.T @ (basis @ v[columns])
        return out

    guess = project(start)
    guess[columns] += particular
    return guess, project


def _cg(multiply, rhs, initial, project):
    result = initial.copy()
    residual = project(rhs - multiply(result))
    direction = residual.copy()
    norm_sq = residual @ residual
    threshold = max(1.e-23, norm_sq * 1.e-20)
    for step in range(min(4 * len(rhs) + 8, 1800)):
        if norm_sq <= threshold:
            return result, step
        image = project(multiply(direction))
        curvature = direction @ image
        if curvature <= 0:
            raise _Reject("RANK_DEFICIENT")
        alpha = norm_sq / curvature
        result += alpha * direction
        residual -= alpha * image
        new_norm_sq = residual @ residual
        direction = residual + direction * (new_norm_sq / norm_sq)
        norm_sq = new_norm_sq
    raise _Reject("NO_CONVERGENCE")


def _signed(x, tri):
    a, b, c = x[tri].transpose(1, 0, 2)
    ab, ac = b - a, c - a
    return ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]


def _validate(x, original, tri, ordered, straight, allow_existing_flips):
    if not np.isfinite(x).all():
        raise _Reject("NONFINITE_RESULT")
    signed = _signed(x, tri)
    edges = x[tri] - x[np.roll(tri, 1, axis=1)]
    if np.any(np.abs(signed) <= 1.e-12 * np.sum(edges * edges, axis=2).max(axis=1)):
        raise _Reject("COLLAPSED_UV")
    if np.any((signed < 0) & ((_signed(original, tri) >= 0) | (not allow_existing_flips))):
        raise _Reject("FLIPPED_UV")
    for index_in_list, group in enumerate(ordered + straight):
        line = x[list(group)]
        direction = line[-1] - line[0]
        if direction @ (original[group[-1]] - original[group[0]]) < 0 or np.any(
            np.diff(line, axis=0) @ direction <= 0
        ):
            raise _Reject("ORDER_CHANGED")
        if index_in_list >= len(ordered):
            normal = np.array([-direction[1], direction[0]]) / np.linalg.norm(direction)
            if np.max(np.abs((line - line[0]) @ normal)) > 1.e-9:
                raise _Reject("LINE_RESIDUAL")


def solve_conformal(
    xyz, triangles, uv, *, equal_u=(), equal_v=(), anchors=None,
    straight=(), ordered=(), density=None, proximity=0.001,
    shape_weight=0.25, shape_steps=3, shape_faces=None, allow_existing_flips=False,
) -> ConformalResult:
    """Solve in UV site order. Each anchor value is (u or None, v or None).

    Equalities merge arbitrary sets of scalar coordinates. Only straight and
    ordered take paths in station order. Density is UV length per mesh unit,
    inferred from total area if omitted. Shape faces are triangle indices.
    With proximity=shape_weight=0 this is pure two-pin (or more) LSCM.
    """
    try:
        source = tuple(tuple(map(float, pair)) for pair in uv)
    except (TypeError, ValueError, OverflowError):
        return ConformalResult((), "INVALID_INPUT")
    steps = iterations = 0
    if np is None:
        return ConformalResult(source, "NUMPY_UNAVAILABLE")
    try:
        orig = np.asarray(source, dtype=float)
        points = np.asarray(xyz, dtype=float)
        tri = np.asarray(triangles)
        n = len(source)
        if not (n >= 3 and points.shape == (n, 3) and orig.shape == (n, 2)
                and tri.ndim == 2 and tri.shape[1] == 3 and len(tri) and tri.dtype.kind in "iu"
                and tri.min() >= 0 and tri.max() < n and np.isfinite(points).all()
                and np.isfinite(orig).all() and np.isfinite([proximity, shape_weight]).all()
                and proximity >= 0 and shape_weight >= 0 and index(shape_steps) >= 1):
            raise _Reject("INVALID_INPUT")
        if len(np.unique(tri)) != n:
            raise _Reject("UNUSED_SITE")
        labels, pins = _variables(n, equal_u, equal_v, anchors or {})
        lines = (_indices(g, n) for g in straight)
        straight = tuple(sorted({min(g, g[::-1]) for g in lines}))
        ordered = tuple(_indices(g, n) for g in ordered)
        if any(len(g) < 2 for g in straight + ordered):
            raise _Reject("INVALID_LINE")
        ordered += tuple(g for g in straight if len(g) == 2)
        straight = tuple(g for g in straight if len(g) > 2)
        if proximity == 0:
            _check_gauge(tri, pins[labels])

        area, gx, gy = _metric(points, tri)
        center = orig.mean(axis=0)
        span = np.ptp(orig, axis=0).max()
        if span == 0:
            raise _Reject("DEGENERATE_REFERENCE")
        uv0 = (orig - center) / span
        uv_scale = (np.sqrt(np.abs(_signed(uv0, tri)).sum() / area.sum())
                    if density is None else density / span)
        if not np.isfinite(uv_scale) or (shape_weight and uv_scale <= 0):
            raise _Reject("INVALID_DENSITY")
        fixed = np.full_like(pins, np.nan)
        fixed[labels] = (pins[labels] - center) / span
        weights = np.zeros(len(tri))
        if shape_faces is None:
            weights.fill(shape_weight)
        else:
            weights[list(_indices(shape_faces, len(tri)))] = shape_weight
        multiply, scale, rhs, counts = _system(tri, labels, fixed, area, gx, gy, weights, proximity)
        fixed = np.nan_to_num(fixed)
        initial = np.bincount(labels.ravel(), uv0.ravel())
        rhs += proximity * initial
        guess = np.divide(initial / counts, scale, out=np.zeros_like(scale), where=scale > 0)
        x = np.where(np.isfinite(pins[labels]), fixed[labels], uv0)
        rounds = shape_steps if weights.any() else 1
        for steps in range(1, rounds + (20 if straight else 0) + 1):
            if steps <= rounds:
                target = rhs.copy()
                if weights.any():
                    target += _polar_targets(x, tri, labels, gx, gy, weights, uv_scale)
            start, project = _project_lines(x, straight, labels, scale, fixed, guess)
            guess, count = _cg(multiply, scale * target, start, project)
            iterations += count
            previous = x
            x = (fixed + scale * guess)[labels]
            if np.max(np.abs(x - previous)) < 1.e-10:
                break
        _validate(x, uv0, tri, ordered, straight, allow_existing_flips)
        result = np.where(np.isfinite(pins[labels]), pins[labels], x * span + center)
        return ConformalResult(tuple(map(tuple, result.tolist())), None, iterations, steps)
    except _Reject as error:
        return ConformalResult(source, str(error), iterations, steps)
    except (ValueError, IndexError, TypeError, OverflowError, FloatingPointError, np.linalg.LinAlgError):
        return ConformalResult(source, "INVALID_SYSTEM", iterations, steps)

