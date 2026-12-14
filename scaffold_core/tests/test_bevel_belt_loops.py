"""
Layer: tests

Rules:
- Bind all bevels on a closed cube through the real topology and relation passes.
- Check belt centers against original patch loops, including incomplete markings.
"""

from collections import Counter
from dataclasses import replace
from itertools import product
from math import atan, fsum

import pytest

from scaffold_core.layer_1_topology.model import BoundaryLoopKind
from scaffold_core.pipeline import bevel_belts
from scaffold_core.pipeline.bevel_belts import inspect_bevel_belts
from scaffold_core.pipeline.bevel_binding import bind_bevels
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.strip_patches import _mesh


def _cube(omit=None, transform=None, hole=None):
    # Three vertices per original corner, one on each incident support.
    # Bits x,y,z set the signs. Each outward face has its own seam loop.
    points, faces, strips, rails, contacts = {}, {}, [], [], []

    def vertex(corner, axis):
        return f"v{corner}{axis}"

    def edge(a, b):
        return (f"e_{min(a, b)}_{max(a, b)}",)

    for corner in range(8):
        tri = tuple(vertex(corner, i) for i in range(3))
        faces[f"node{corner}"] = tri if corner.bit_count() % 2 else tri[::-1]
        for i, vid in enumerate(tri):
            points[vid] = tuple((1 if corner & (1 << j) else -1) * (1. if j == i else .8) for j in range(3))

    for i in range(3):
        j, k = (i + 1) % 3, (i + 2) % 3
        for side in (0, 1):
            lo = side << i
            hi = lo | (1 << j)
            base = tuple(vertex(c, i) for c in (lo, hi, hi | (1 << k), lo | (1 << k)))
            faces[f"base{i}{side}"] = base if side else base[::-1]
            for other in (0, 1):
                start = lo | (other << j)
                end = start | (1 << k)
                a, b, c, d = vertex(start, i), vertex(start, j), vertex(end, j), vertex(end, i)
                name = f"strip{i}{side}{other}"
                faces[name] = (a, b, c, d) if side == other else (d, c, b, a)
                if name != omit:
                    index = len(strips)
                    strips.append(frozenset((name,)))
                    rails.append(("OPEN", edge(a, d), edge(b, c), edge(a, b), edge(d, c)))
                    contacts.extend(((index, start, edge(a, b)), (index, end, edge(d, c))))

    seams = {tuple(sorted((a, b))) for face in faces.values() for a, b in zip(face, face[1:] + face[:1])}
    if hole:
        outer = faces.pop("base00")
        inner = [f"{hole}{i}" for i in range(4)]
        for i, vid in enumerate(outer):
            x, y, z = points[vid]
            points[inner[i]] = (x, y / 2, z / 2)
            j = (i + 1) % 4
            faces[f"wall{i}"] = (vid, outer[j], inner[j], inner[i])
    if transform:
        points = {key: transform(*value) for key, value in points.items()}
    source = _mesh("bevel_cube", points, faces, sorted(seams))
    context = run_pass_1_relations(run_pass_0(source))
    nodes = tuple(frozenset((f"node{i}",)) for i in range(8))
    binding = bind_bevels(context, strips=tuple(strips), junctions=nodes, rails=tuple(rails), contacts=tuple(contacts))
    return context, binding


def _center_face(topology, belt):
    # The four original cube corners meeting the profiles must have exactly
    # one fixed bit. This oracle does not use belt orientation or rail order.
    names = [topology.patches[s.profile.junction_id].source_face_ids[0] for s in belt.steps]
    corners = {int(name.removeprefix("node")) for name in names}
    assert len(corners) == len(belt.steps)
    (i, side), = [(i, v) for i in range(3) for v in (0, 1) if all((c >> i) & 1 == v for c in corners)]
    return f"base{i}{side}"


def _check_center(topology, belt, expected):
    center = belt.center
    assert belt.center_status == "CONFIRMED"
    assert center is topology.loops[center.id]
    assert center.kind is BoundaryLoopKind.OUTER
    assert belt.center_winding == "POSITIVE"
    assert topology.patches[center.patch_id].source_face_ids == (expected,)
    assert len(center.patch_chain_ids) == len(belt.steps) == 4


def test_chamfered_cube_has_three_reciprocal_pairs_and_six_exact_original_loops():
    context, binding = _cube()
    topology = context.topology_snapshot
    assert not context.diagnostics.has_blocking
    assert len(topology.patches) == 26
    assert (len(binding.strips), len(binding.junctions), len(binding.contacts)) == (12, 8, 24)
    pairs = inspect_bevel_belts(context, binding)
    assert len(pairs) == 3
    centers, uses = [], []
    for pair in pairs:
        assert pair.status == "PAIRED" and len(pair.belts) == 2 and len(pair.supports) == 4
        for belt in pair.belts:
            assert belt.status == "CLOSED"
            expected = _center_face(topology, belt)
            _check_center(topology, belt, expected)
            centers.append(expected)
        for support in pair.supports:
            assert support.loop.kind is BoundaryLoopKind.OUTER
            assert support.winding == "POSITIVE"
            a, b = support.first, support.second
            assert a.entry.outgoing.use is a.exit.incoming.use
            assert b.entry.outgoing.use is b.exit.incoming.use
            first, second = a.entry.outgoing.use, b.entry.outgoing.use
            assert first.loop_id == second.loop_id
            assert (first.position_in_loop - second.position_in_loop) % 4 == 2
            uses.extend((first.id, second.id))
    assert sorted(centers) == [f"base{i}{side}" for i in range(3) for side in (0, 1)]
    assert len(set(uses)) == 24


@pytest.mark.parametrize("prefix", ("a", "z"))
def test_equal_size_hole_and_perimeter_do_not_swap_when_the_hole_is_renumbered(prefix):
    context, binding = _cube(hole=prefix)
    top = context.topology_snapshot
    patch, = (p for p in top.patches.values() if "wall0" in p.source_face_ids)
    pairs = inspect_bevel_belts(context, binding)
    belt, = (b for p in pairs for b in p.belts if b.center.patch_id == patch.id)
    assert belt.center_winding == "POSITIVE"
    spans = [s for p in pairs for s in p.supports if s.loop.patch_id == patch.id]
    assert len(spans) == 2 and all(s.loop is belt.center and s.winding == "POSITIVE" for s in spans)
    inner, = (top.loops[i] for i in patch.loop_ids if i != belt.center.id)
    assert bevel_belts._projected_winding(context, inner) == "NEGATIVE"


def test_cancelling_normals_keep_the_confirmed_topological_center_without_claiming_a_winding():
    context, binding = _cube()
    facts = context.geometry_facts
    patches = {k: replace(p, normal=(0., 0., 0.)) for k, p in facts.patch_facts.items()}
    context = replace(context, geometry_facts=replace(facts, patch_facts=patches))
    pairs = inspect_bevel_belts(context, binding)
    assert len(pairs) == 3 and all(p.status == "PAIRED" for p in pairs)
    assert all(b.center_status == "CONFIRMED" and b.center_winding == "UNRESOLVED"
               for p in pairs for b in p.belts)


@pytest.mark.parametrize("reason", ("NON_RECIPROCAL_RAILS", "SUPPORT_TURN_UNRESOLVED"))
def test_equal_strip_sets_cannot_override_conflicting_evidence(monkeypatch, reason):
    context, binding = _cube()
    first, *others = bevel_belts.bevel_profiles(context, binding)
    port, peer = first.ports
    changed = (replace(port, rail=replace(port.rail)) if reason == "NON_RECIPROCAL_RAILS"
               else replace(port, inner_turns=None))
    profiles = (replace(first, ports=(changed, peer)), *others)
    monkeypatch.setattr(bevel_belts, "bevel_profiles", lambda *_: profiles)
    pairs = inspect_bevel_belts(context, binding)
    assert Counter(p.status for p in pairs) == {"PAIRED": 2, reason: 1}
    failure, = (p for p in pairs if p.status == reason)
    assert len(failure.belts) == 2 and not failure.supports


def test_one_profile_cycle_does_not_count_its_turns_twice_as_a_support_span(monkeypatch):
    context, binding = _cube()
    profile = bevel_belts.bevel_profiles(context, binding)[0]
    incoming, outgoing = sorted(profile.ports, key=lambda p: p.endpoint)
    use = incoming.use
    vertex, = context.topology_snapshot.vertices[use.start_vertex_id].source_vertex_ids
    rail = replace(outgoing.rail, patch_id=use.patch_id, loop_id=use.loop_id)
    returning = replace(outgoing, use=use, rail=rail, source_vertex_id=vertex)
    profile = replace(profile, ports=(incoming, returning))
    monkeypatch.setattr(bevel_belts, "bevel_profiles", lambda *_: (profile,))
    pair, = inspect_bevel_belts(context, binding)
    belt, = pair.belts
    assert belt.status == "CLOSED" and belt.turns == profile.turns
    assert pair.status == "SINGLE_STRIP_LOOP" and not pair.supports


@pytest.mark.parametrize("side,slope", product((0, 1), (0., .002, -.125, .25)))
def test_a_sloping_end_moves_the_turn_to_that_support_on_both_boundaries(side, slope):
    # In each planar flank the moving end changes an interior angle by
    # atan(slope). Across the end panel one walks through BOTH flanks.
    def change(x, y, z):
        if (x > 0) == side:
            x += slope * z
        return 3 * z, 3 * x, 3 * y  # rotate and rescale without changing the metric angles

    context, binding = _cube(transform=change)
    pairs = inspect_bevel_belts(context, binding)
    assert len(pairs) == 3 and all(p.status == "PAIRED" for p in pairs)
    face = lambda pid: context.topology_snapshot.patches[pid].source_face_ids[0]
    ring, = (p for p in pairs if {face(b.center.patch_id) for b in p.belts} == {"base20", "base21"})
    angle = abs(atan(slope))
    for support in ring.supports:
        name = face(support.first.entry.outgoing.use.patch_id)
        factor = {f"base0{side}": 2, f"base0{1 - side}": 0, "base10": 1, "base11": 1}[name]
        assert abs(support.first.net_turn) == pytest.approx(factor * angle)
        assert support.second.net_turn == pytest.approx(-support.first.net_turn)
    for belt in ring.belts:
        assert len(belt.turns) == 8
        assert abs(fsum(belt.turns)) == pytest.approx(2 * angle)
    if slope:
        # A different path sees equal and opposite changes, despite a
        # non-zero bend. Its compensated sum cannot prove straightness.
        assert any(abs(span.net_turn) < 1.e-12 and span.total_bend > angle
                   for p in pairs for s in p.supports for span in (s.first, s.second))


@pytest.mark.parametrize("i,side,other", product(range(3), (0, 1), (0, 1)))
def test_omitting_a_strip_breaks_two_belts_and_invalidates_two_other_centers(i, side, other):
    context, binding = _cube(omit=f"strip{i}{side}{other}")
    topology = context.topology_snapshot
    pairs = inspect_bevel_belts(context, binding)
    assert Counter(p.status for p in pairs) == {"PAIRED": 2, "OPEN_PAIR": 1}
    j, k = (i + 1) % 3, (i + 2) % 3
    seen = set()
    for pair in pairs:
        for belt in pair.belts:
            face = _center_face(topology, belt)
            seen.add(face)
            if face in (f"base{k}0", f"base{k}1"):
                assert (belt.status, belt.center_status, belt.center) == ("OPEN", "NOT_CLOSED", None)
            elif face in (f"base{i}{side}", f"base{j}{other}"):
                assert (belt.status, belt.center_status, belt.center) == ("CLOSED", "MISSING_RAIL", None)
            else:
                _check_center(topology, belt, face)
    assert len(seen) == 6
