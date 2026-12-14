"""
Layer: 5 - Runtime

Rules:
- Per-axis least-squares solve of one island skeleton (G5a): nodes joined by
  cross-axis runs share one coordinate (a component); each own-axis run is
  one length equation between two components.
- An equation's sign is its run's sign alone (rails, stitched and mark
  joins, corner orientation, or a frame or strip layout); the solve never
  turns a sign by a 3D direction (plan Slice AM).
- Every connected group of equations is solved with its own gauge; no
  singular block is left to the dense solver.
- An OBLIQUE bridge run of a bridged right corner may add one equation
  per axis with its given offset (frame-free islands; skeleton.py).
- A run the skeleton names unmeasured (on a line the mark of a ladder
  strip made from several lines that yielded its length, plan Slices AL,
  AM) adds no equation; it keeps its role, so its line still joins its
  nodes on the cross axis.
- The solve names the runs of its contradictory equations, so the
  skeleton can let a line the mark made yield its length and solve again.
- An island with a rigid unfolded frame anchors every group to the frame:
  the mean of its nodes' solved coordinate equals the mean of their frame
  coordinate. Without a frame only the largest group keeps coordinates;
  the others stay unpinned with one diagnostic per axis.
- Residuals up to the island's drift are absorbed (1 mm per metre of the
  island, plan Slice S); larger ones are contradictions.
- Contradictions -> UNCONSTRAINED + diagnostics, never silent smearing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from math import isfinite
from typing import Mapping

RESIDUAL_TOLERANCE = 1e-5
# Modelling drift the solve absorbs: 1 mm per metre (plan Slice S) of the
# island: of its rigid frame's extent, or without a frame of the larger of
# its two axis spans (skeleton.py); larger residuals are contradictions.
RESIDUAL_TOLERANCE_PER_SPAN = 1e-3
GAUGE_WEIGHT = 1e6


@dataclass(frozen=True)
class AxisRow:
    """Accepted equality of two node interpolants on this axis, on one face."""

    run_id: str
    face_id: str
    edge_id: str
    extension_edge_id: str
    patch_id: str
    vertex_id: str
    source_vertex_id: str
    left: tuple[tuple[str, float], ...]
    right: tuple[tuple[str, float], ...]
    already_aligned: bool = False


@dataclass(frozen=True)
class AxisSolve:
    axis: str
    coordinate_by_node: Mapping[str, float]
    residual_max: float
    # Original solve-order indices, not indices into the sorted equation
    # snapshot. Use contradiction_by_run to identify conflicting targets.
    unconstrained_components: tuple[int, ...]
    equation_count: int
    # Framed island: nodes whose coordinate is their frame coordinate alone
    # (their component has no equation on this axis).
    frame_only_nodes: frozenset[str] = field(default_factory=frozenset)
    # The run of each contradictory equation (its residual over the
    # tolerance) -> the largest such residual of that run, before the
    # contradictory components are dropped.
    contradiction_by_run: Mapping[str, float] = field(default_factory=dict)
    # Submitted component offsets (start, end, signed target, run), including
    # rejected groups. Only coordinate_by_node says which nodes were placed.
    equations: tuple[tuple[str, str, float, str], ...] = ()
    # A row already satisfied adds provenance without changing the solution.
    rows: tuple[AxisRow, ...] = field(default=(), compare=False)


def axis_components(runs, roles, role_name, node_by_run_end):
    parents: dict[str, str] = {}

    def find(item: str) -> str:
        parents.setdefault(item, item)
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    for e in runs:
        start = node_by_run_end[(e.id, "START")]
        end = node_by_run_end[(e.id, "END")]
        parents.setdefault(start, start)
        parents.setdefault(end, end)
        if roles.get(e.id) == role_name:
            ra, rb = find(start), find(end)
            if ra != rb:
                parents[max(ra, rb)] = min(ra, rb)
    return {node: find(node) for node in parents}


def solve_axis(
    axis_name, runs, roles, signs, node_by_run_end, diagnostics, drift=None, length_of=None,
    frame_coordinate_by_node=None, bridge_offset_by_run=None, unmeasured_run_ids=frozenset(),
):
    """P7 semantics: the A coordinate lives on COLUMN components (nodes
    connected by AXIS_B runs share one A value) and is constrained by
    AXIS_A run lengths; symmetric for B on ROW components.

    Each own-axis run with a sign adds sign * length between the components
    of its START and END; the sign is used as given.
    length_of overrides run lengths (a strip island's scaled lengths).
    frame_coordinate_by_node gives, in an island with a rigid unfolded frame,
    each node's frame coordinate along this axis; None without a frame.
    bridge_offset_by_run gives, for an OBLIQUE bridge run of a bridged right
    corner, its END minus START coordinate along this axis: one equation
    between the components of its two ends. It unions no nodes. Ends in one
    component add it only when the offset is not zero within
    RESIDUAL_TOLERANCE; then the residual check judges it.
    unmeasured_run_ids: runs that add no length equation although they keep
    their role (their nodes still share the cross coordinate).
    drift is the residual the solve absorbs; None takes it from this axis'
    own span alone (axis_span), which the skeleton never relies on.
    The result names the runs of the contradictory equations
    (contradiction_by_run) together with their residuals.
    """

    component_of, equations = _axis_equations(
        axis_name, runs, roles, signs, node_by_run_end, length_of, bridge_offset_by_run, unmeasured_run_ids,
    )
    coords, residuals = _lstsq(equations)
    if drift is None:
        drift = RESIDUAL_TOLERANCE_PER_SPAN * _span(coords, equations)
    # In a rigid frame the jog check and the solve share one drift (plan Slice U).
    tolerance = max(RESIDUAL_TOLERANCE, drift)
    bad = [i for i, r in enumerate(residuals) if abs(r) > tolerance]
    contradiction_by_run: dict[str, float] = {}
    for index in bad:
        run_id = equations[index][3]
        contradiction_by_run[run_id] = max(contradiction_by_run.get(run_id, 0.0), abs(residuals[index]))
    unconstrained: tuple[int, ...] = ()
    bad_components: set[str] = set()
    kept = equations
    if bad:
        bad_components = {equations[i][0] for i in bad} | {equations[i][1] for i in bad}
        diagnostics.append(
            f"{axis_name}: {len(bad)} contradictory equations -> UNCONSTRAINED components"
        )
        kept = [
            eq for index, eq in enumerate(equations)
            if index not in set(bad) and eq[0] not in bad_components and eq[1] not in bad_components
        ]
        coords, residuals = _lstsq(kept)
        unconstrained = tuple(sorted({index for index in bad}))
    residual_max = max((abs(r) for r in residuals), default=0.0)
    coords, alone = _place_groups(
        axis_name, coords, kept, component_of, bad_components, frame_coordinate_by_node, diagnostics
    )
    coordinate_by_node = {
        node: coords[component]
        for node, component in component_of.items()
        if component in coords
    }
    frame_only = frozenset(node for node, component in component_of.items() if component in alone)
    return AxisSolve(
        axis_name, coordinate_by_node, residual_max, unconstrained, len(equations), frame_only, contradiction_by_run,
        equations=tuple(sorted(equations)),
    )


def axis_span(axis_name, runs, roles, signs, node_by_run_end, length_of=None, bridge_offset_by_run=None) -> float:
    """The island's span along one axis: the largest coordinate range of an equation group, all equations kept.

    An island without a rigid frame absorbs drift per metre of the larger
    of its two axis spans (skeleton.py): an equation on one axis compares
    distances between rows that run along the other axis, so its error
    grows with the island's extent along that other axis. Every signed
    own-axis run counts, also one the skeleton later solves unmeasured.
    """

    _component_of, equations = _axis_equations(
        axis_name, runs, roles, signs, node_by_run_end, length_of, bridge_offset_by_run,
    )
    coords, _residuals = _lstsq(equations)
    return _span(coords, equations)


def _span(coords, equations) -> float:
    return max(
        (max(coords[component] for component in group) - min(coords[component] for component in group)
         for group in _equation_groups(equations)),
        default=0.0,
    )


def _axis_equations(
    axis_name, runs, roles, signs, node_by_run_end, length_of, bridge_offset_by_run, unmeasured_run_ids=frozenset(),
):
    """The components of one axis and its equations (start, end, value, run id).

    Each value is the run's sign times its length, as given: runs between
    the same two cross components are not compared by their 3D directions
    (plan Slice AM; an unsigned run adds no equation).
    """

    own_role = "AXIS_A" if axis_name == "AXIS_A" else "AXIS_B"
    cross_role = "AXIS_B" if axis_name == "AXIS_A" else "AXIS_A"
    component_of = axis_components(runs, roles, cross_role, node_by_run_end)
    equations = []
    for e in runs:
        if roles.get(e.id) != own_role or e.id not in signs:
            continue  # an unsigned run (unordered island rail) adds no equation
        if e.id in unmeasured_run_ids:
            continue  # a line the mark made: straight, its length unknown (plan Slice AL)
        start = component_of.get(node_by_run_end[(e.id, "START")])
        end = component_of.get(node_by_run_end[(e.id, "END")])
        if start is None or end is None or start == end:
            continue
        run_length = e.length if length_of is None else length_of[e.id]
        equations.append((start, end, signs[e.id] * run_length, e.id))
    for e in runs:
        offset = (bridge_offset_by_run or {}).get(e.id)
        if offset is None or roles.get(e.id) in (own_role, cross_role):
            continue
        start = component_of.get(node_by_run_end[(e.id, "START")])
        end = component_of.get(node_by_run_end[(e.id, "END")])
        if start is None or end is None or (start == end and abs(offset) <= RESIDUAL_TOLERANCE):
            continue
        equations.append((start, end, offset, e.id))
    return component_of, equations


def _place_groups(axis_name, coords, equations, component_of, excluded, frame_coordinate_by_node, diagnostics):
    """Give each equation group (and each component without an equation) its origin.

    Framed island: a group is shifted so the mean of its nodes' solved
    coordinate equals the mean of their frame coordinate; a component with no
    equation takes the mean frame coordinate of its nodes. Without a frame the
    largest group (by node count; tie: the group holding the lexically
    smallest node id) keeps its coordinates and the other groups are dropped.
    Dropped groups are counted in one diagnostic. Every equation comes from
    a framed run, so in a frame each group has framed nodes. UNCONSTRAINED
    components stay excluded.
    Returns the placed coordinates and the components placed from the frame
    alone.
    """

    nodes_by_component: dict[str, list[str]] = {}
    for node, component in sorted(component_of.items()):
        nodes_by_component.setdefault(component, []).append(node)
    groups = _equation_groups(equations)
    dropped: list[list[str]] = []
    placed: dict[str, float] = {}
    alone: set[str] = set()
    if frame_coordinate_by_node is None:
        if groups:
            main = min(groups, key=lambda group: (
                -sum(len(nodes_by_component[component]) for component in group),
                min(node for component in group for node in nodes_by_component[component]),
            ))
            placed = {component: coords[component] for component in main}
            dropped = [group for group in groups if group is not main]
    else:
        grouped = {component for group in groups for component in group}
        singles = [
            [component] for component in sorted(nodes_by_component)
            if component not in grouped and component not in excluded
        ]
        for group in groups + singles:
            offsets = [
                frame_coordinate_by_node[node] - coords.get(component, 0.0)
                for component in group
                for node in nodes_by_component[component]
                if node in frame_coordinate_by_node
            ]
            if not offsets:
                continue  # only a component with no equation can lie outside the frame
            shift = sum(offsets) / len(offsets)
            if group[0] not in grouped:
                alone.add(group[0])
            for component in group:
                placed[component] = coords.get(component, 0.0) + shift
    if dropped:
        node_count = sum(len(nodes_by_component[component]) for group in dropped for component in group)
        diagnostics.append(
            f"{axis_name}: {node_count} nodes in {len(dropped)} equation groups not tied to the gauge -> unpinned"
        )
    return placed, alone


def _equation_groups(equations) -> list[list[str]]:
    """Components joined by equations, each group sorted, groups by first member."""

    return _connected_groups((a, b) for a, b, _, _ in equations)


def _connected_groups(links):
    parents: dict[str, str] = {}

    def find(item: str) -> str:
        parents.setdefault(item, item)
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    for start, end in links:
        ra, rb = find(start), find(end)
        if ra != rb:
            parents[max(ra, rb)] = min(ra, rb)
    members: dict[str, list[str]] = {}
    for item in sorted(parents):
        members.setdefault(find(item), []).append(item)
    return [members[root] for root in sorted(members)]


def row_groups(skeleton, runs, axis, rows):
    """Group rows only where they share components or the same frame gauge."""

    components, equations = _axis_equations(
        axis, runs, skeleton.axis_role_by_run, skeleton.orientation_by_run, skeleton.node_by_run_end, None, None,
    )
    links = [(a, b) for a, b, _, _ in equations]
    for _, pairs in rows:
        nodes = [components[n] for pair in pairs for site in pair for n in site]
        links.extend((nodes[0], n) for n in nodes)
    root = {c: group[0] for group in _connected_groups(links) for c in group}
    groups = {}
    for label, pairs in rows:
        anchor = next(iter(pairs[0][0]))
        groups.setdefault(root[components[anchor]], []).append((label, pairs))
    return groups.values()


MAX_ROW_CONSTRAINTS = 128  # Bound the extra dense solve per connected block.


def align_axis_rows(solve, runs, roles, signs, node_by_run_end, frame, drift, equalities, locked):
    """Move only participating components, preserving each group's framed mean.

    Each equality is a difference between two existing node interpolants.
    Project the prior solution onto all their zero sets together. A component
    is indivisible. No new length, sign, group, or pin is introduced.
    """

    if solve.unconstrained_components or solve.contradiction_by_run:
        return solve, "CONTRADICTION"
    components, equations = _axis_equations(solve.axis, runs, roles, signs, node_by_run_end, None, None)
    before = solve.coordinate_by_node
    fixed = {components[n] for n in locked | solve.frame_only_nodes}
    constraints = []
    for left, right in equalities:
        coeff = Counter()
        gap = 0.0
        for side, sign in ((left, 1), (right, -1)):
            for node, weight in side.items():
                coeff[components[node]] += sign * weight
                gap += sign * weight * before[node]
        constraints.append(({c: w for c, w in coeff.items() if w and c not in fixed}, -gap))
    if all(abs(gap) <= RESIDUAL_TOLERANCE for _, gap in constraints):
        return solve, None
    movable = {c for coeff, _ in constraints for c in coeff}
    counts = Counter(components[n] for n in frame)
    for group in _equation_groups(equations):
        weights = {c: counts[c] for c in group if c in movable}
        if weights:
            constraints.append((weights, 0.0))
    if len(constraints) > MAX_ROW_CONSTRAINTS:
        return solve, "LIMIT"
    # Minimum displacement satisfying A delta = b is A^T (A A^T)^-1 b.
    # Dependent rows are possible. Check every original equality afterwards.
    matrix = [[sum(w * other.get(c, 0.0) for c, w in coeff.items()) for other, _ in constraints]
              for coeff, _ in constraints]
    multipliers = _solve_dense(matrix, [gap for _, gap in constraints])
    delta = {c: sum(k * coeff.get(c, 0.0) for k, (coeff, _) in zip(multipliers, constraints)) for c in sorted(movable)}
    tolerance = max(RESIDUAL_TOLERANCE, drift)
    if any(not isfinite(d) or abs(d) > tolerance for d in delta.values()):
        return solve, "DRIFT"
    if any(abs(sum(w * delta[c] for c, w in coeff.items()) - gap) > 1e-9 for coeff, gap in constraints):
        return solve, "INCOMPATIBLE"
    after = {n: value + delta.get(components[n], 0.0) for n, value in before.items()}
    if any(n not in frame or abs(after[n] - frame[n]) > drift for n in before if after[n] != before[n]):
        return solve, "FRAME_DRIFT"
    values = {components[n]: value for n, value in after.items()}
    worst = 0.0
    for a, b, length, _ in equations:
        span = values[b] - values[a]
        if span * length <= 0.0:
            return solve, "DIRECTION"
        worst = max(worst, abs(span - length))
    if worst > tolerance:
        return solve, "RESIDUAL"
    return replace(solve, coordinate_by_node=after, residual_max=worst), None


def _lstsq(equations):
    """Least squares per equation group; each group gauges its first component."""

    coords: dict[str, float] = {}
    group_of: dict[str, int] = {}
    groups = _equation_groups(equations)
    for group_index, group in enumerate(groups):
        for node in group:
            group_of[node] = group_index
    equations_by_group: dict[int, list] = {}
    for equation in equations:
        equations_by_group.setdefault(group_of[equation[0]], []).append(equation)
    for group_index, nodes in enumerate(groups):
        index = {node: i for i, node in enumerate(nodes)}
        n = len(nodes)
        ata = [[0.0] * n for _ in range(n)]
        atb = [0.0] * n
        for start, end, value, _eid in equations_by_group[group_index]:
            for (a, ca) in ((index[end], 1.0), (index[start], -1.0)):
                atb[a] += ca * value
                for (b, cb) in ((index[end], 1.0), (index[start], -1.0)):
                    ata[a][b] += ca * cb
        # gauge: pin the group's first node to zero
        ata[0][0] += GAUGE_WEIGHT
        solution = _solve_dense(ata, atb)
        coords.update({node: solution[index[node]] for node in nodes})
    residuals = [coords[end] - coords[start] - value for start, end, value, _eid in equations]
    return coords, residuals


def _solve_dense(matrix, vector):
    n = len(vector)
    a = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            continue
        a[col], a[pivot] = a[pivot], a[col]
        factor = a[col][col]
        a[col] = [v / factor for v in a[col]]
        for row in range(n):
            if row != col and abs(a[row][col]) > 0.0:
                scale = a[row][col]
                a[row] = [rv - scale * cv for rv, cv in zip(a[row], a[col])]
    return [a[i][n] for i in range(n)]
