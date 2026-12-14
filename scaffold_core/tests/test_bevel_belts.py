"""
Layer: tests

Rules:
- Check direction and original use identity on a real binding and synthetic junctions.
- No missing or silently duplicated profiles on ambiguous or incomplete inputs.
"""

from collections import Counter
from dataclasses import replace
from itertools import permutations

from scaffold_core.layer_1_topology.model import PatchChain
from scaffold_core.pipeline.bevel_belts import trace_bevel_belts
from scaffold_core.pipeline.bevel_profiles import BevelPort, BevelProfile, bevel_profiles
from scaffold_core.pipeline.bevel_binding import bind_bevels
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations
from scaffold_core.tests.fixtures.bevel_patches import make_corner_bevel_source


def _real_profiles():
    ctx = run_pass_1_relations(run_pass_0(make_corner_bevel_source(rows=3, marked=False)))
    binding = bind_bevels(
        ctx, strips=(frozenset(("f1", "f4", "f7")),), junctions=(), contacts=(),
        rails=(("OPEN", ("e0", "e10", "e17"), ("e4", "e13", "e20"), ("e6",), ("e21",)),),
    )
    return bevel_profiles(ctx, binding)


def _use(name):
    return PatchChain(name, "edge:" + name, "support", "outer", 1, 0, name + ":a", name + ":b")


def _profile(name, incoming, outgoing, *, reverse=False):
    before = replace(incoming, id="railA:" + name, chain_id="a:" + name, start_vertex_id=incoming.end_vertex_id)
    after = replace(outgoing, id="railB:" + name, chain_id="b:" + name, end_vertex_id=outgoing.start_vertex_id)
    ports = (BevelPort(incoming, "END", incoming.end_vertex_id, before),
             BevelPort(outgoing, "START", outgoing.start_vertex_id, after))
    return BevelProfile(name, "START", ports[::-1] if reverse else ports, (0.3, -0.2), "MEASURED", "junction", (name,))


def _trace(profiles):
    belts = trace_bevel_belts(iter(profiles))
    assert Counter(id(step.profile) for b in belts for step in b.steps) == Counter(map(id, profiles))
    for belt in belts:
        if belt.status not in ("OPEN", "CLOSED"):
            assert len(belt.steps) == 1
            continue
        other = belt.steps[1:] + (belt.steps[:1] if belt.status == "CLOSED" else ())
        for a, b in zip(belt.steps, other):
            assert a.outgoing.use is b.incoming.use
            assert a.outgoing.endpoint == "START" and b.incoming.endpoint == "END"
            assert a.outgoing.source_vertex_id != b.incoming.source_vertex_id
    return belts


def test_actual_free_ends_close_on_the_two_distinct_supports():
    start, end = _real_profiles()
    assert start.junction_id is end.junction_id is None
    belt, = _trace((start, end))
    assert belt.status == "CLOSED"
    assert {s.profile.slot: s.reverse for s in belt.steps} == {"START": False, "END": True}
    assert _trace((end, start)) == (belt,)


def test_open_walk_head_and_direction_come_from_supports_even_with_shuffled_ids():
    a, b, c, d = map(_use, "abcd")
    profiles = (_profile("z", a, b, reverse=True), _profile("m", b, c), _profile("a", c, d, reverse=True))
    for order in permutations(profiles):
        belt, = _trace(order)
        assert belt.status == "OPEN"
        assert tuple(s.profile for s in belt.steps) == profiles
        assert tuple(s.reverse for s in belt.steps) == (True, False, True)
        assert belt.steps[0].incoming.use is a and belt.steps[-1].outgoing.use is d


def test_cycle_order_cannot_be_reversed_to_prefer_an_id():
    a, b, c = map(_use, "abc")
    profiles = (_profile("a", a, b), _profile("z", b, c, reverse=True), _profile("m", c, a))
    belt, = _trace(profiles)
    assert belt.status == "CLOSED"
    assert tuple(s.profile for s in belt.steps) == profiles
    for order in permutations(profiles):
        assert _trace(order) == (belt,)


def test_whole_path_counts_each_profile_and_interior_turn_once_and_does_not_close_open_tips():
    a, b, c = map(_use, "abc")
    first = _profile("a", a, b, reverse=True)
    second = _profile("b", b, c)
    start, outside = first.ports
    end, tip = second.ports
    first = replace(first, ports=(replace(start, inner_turns=(.1, .2)), replace(outside, inner_turns=None)))
    second = replace(second, ports=(replace(end, inner_turns=(.1, .2)), replace(tip, inner_turns=None)))
    path, = _trace((second, first))
    assert path.status == "OPEN" and path.turns == (-.2, .3, .1, .2, .3, -.2)
    for missing in (None, (.2, .1)):
        changed = replace(second, ports=(replace(end, inner_turns=missing), tip))
        path, = _trace((first, changed))
        assert path.turns is None


def test_uses_of_the_same_chain_on_outer_inner_and_seam_sides_do_not_connect():
    a, b, c, d = map(_use, "abcd")
    inner = replace(b, id="hole", loop_id="inner")
    mirror = replace(b, id="other-use", orientation_sign=-1, position_in_loop=3)
    belts = _trace((_profile("x", a, b), _profile("y", inner, c), _profile("z", mirror, d)))
    assert len(belts) == 3 and all(b.status == "OPEN" for b in belts)


def test_collision_propagates_in_both_directions_without_affecting_a_separate_path():
    a, b, c, d, e, f, g = map(_use, "abcdefg")
    profiles = (_profile("p", a, b), _profile("q", b, c), _profile("r", c, d),
                _profile("branch", b, e), _profile("safe", f, g))
    belts = _trace(profiles)
    assert {b.steps[0].profile.strip_id: b.status for b in belts} == {
        "p": "AMBIGUOUS_PORT", "q": "AMBIGUOUS_PORT", "r": "AMBIGUOUS_PORT",
        "branch": "AMBIGUOUS_PORT", "safe": "OPEN",
    }
    assert _trace(profiles[::-1]) == belts


def test_invalid_endpoint_direction_cannot_close_a_cycle():
    a, b = map(_use, "ab")
    first, second = _profile("first", a, b), _profile("second", b, a)
    malformed = replace(second, ports=(second.ports[0], replace(second.ports[1], endpoint="END")))
    belts = _trace((first, malformed))
    assert len(belts) == 2 and all(b.status.startswith("AMBIGUOUS") for b in belts)


def test_a_copied_support_or_a_foreign_rail_does_not_prove_identity():
    a, b, c = map(_use, "abc")
    first = _profile("first", a, b)
    second = _profile("second", b, c)
    port, out = second.ports
    for bad in (replace(port, use=replace(b)), replace(port, rail=replace(port.rail, loop_id="hole"))):
        belts = _trace((first, replace(second, ports=(bad, out))))
        assert len(belts) == 2 and all(b.status == "AMBIGUOUS_SUPPORT" for b in belts)


def test_one_step_cycle_needs_distinct_topological_and_source_endpoints():
    a = _use("a")
    profile = _profile("one", a, a)
    assert _trace((profile,))[0].status == "CLOSED"
    p, q = profile.ports
    folded = replace(a, end_vertex_id=a.start_vertex_id)
    for bad in (_profile("one", folded, folded), replace(profile, ports=(p, replace(q, source_vertex_id=p.source_vertex_id)))):
        assert _trace((bad,))[0].status == "AMBIGUOUS_ENDPOINT"


def test_duplicate_profile_and_missing_measurements_are_explicit():
    assert trace_bevel_belts([]) == ()
    a, b = map(_use, "ab")
    profile = _profile("one", a, b)
    failed = BevelProfile("one", "END", (), (), "FAN_UNRESOLVED", None, ("edge",))
    belts = _trace((profile, _profile("one", _use("c"), _use("d")), failed))
    assert Counter(b.status for b in belts) == {"FAN_UNRESOLVED": 1, "AMBIGUOUS_PROFILE": 2}
    assert all(b.status.startswith("AMBIGUOUS") for b in _trace((profile, profile)))
