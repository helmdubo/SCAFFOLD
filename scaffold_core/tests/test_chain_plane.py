"""
Layer: tests

Rules:
- Exercise whole-group measurements on Pass 0 occurrences.
- Check identity and failures independently of downstream consumers.
"""

from dataclasses import FrozenInstanceError, replace
from math import sqrt

import pytest

from scaffold_core.layer_0_source.marks import SourceMark, SourceMarkKind
from scaffold_core.layer_2_geometry.measures import COLLINEAR_SINE, dot, length
from scaffold_core.pipeline.chain_plane import measure_chain_plane
from scaffold_core.pipeline.passes import run_pass_0
from scaffold_core.tests.fixtures.chain_shape_surfaces import make_cone_frustum_band_source, make_single_pentagon_source
from scaffold_core.tests.fixtures.closed_shared_loop import make_closed_shared_boundary_loop_source


def _cube():
    source = make_closed_shared_boundary_loop_source()
    context = run_pass_0(replace(source, marks=tuple(SourceMark(SourceMarkKind.SEAM, e) for e in source.edges)))
    sides = {}
    for use in context.topology_snapshot.patch_chains.values():
        a, b = context.geometry_facts.chain_facts[use.chain_id].source_vertex_run
        sides[(a, b) if use.orientation_sign == 1 else (b, a)] = use
    return context, sides


def test_each_adjacent_pair_has_a_plane_but_the_group_does_not():
    context, sides = _cube()
    x, y, z = sides["v0", "v1"], sides["v1", "v2"], sides["v2", "v6"]
    for pair in ((x, y), (y, z)):
        pair_plane = measure_chain_plane(context, pair)
        assert pair_plane.status == "PLANAR" and pair_plane.deviation == 0.0
    result = measure_chain_plane(context, iter((x, y, z)))
    assert result.status == "NONPLANAR" and result.reason == "OUT_OF_PLANE"
    assert result.deviation > result.roundoff
    assert result.use_ids == (x.id, y.id, z.id)
    for uses in ((z, x, y), (sides["v6", "v2"], sides["v2", "v1"], sides["v1", "v0"])):
        assert measure_chain_plane(context, uses) == replace(result, use_ids=tuple(u.id for u in uses))
    # Two disjoint straight uses can be skew or coplanar.
    assert measure_chain_plane(context, [x, z]).status == "NONPLANAR"
    assert measure_chain_plane(context, [x, sides["v2", "v3"]]).status == "PLANAR"


def test_two_sides_of_one_chain_retain_their_own_ids_and_give_no_unique_plane():
    context, sides = _cube()
    a, b = sides["v0", "v1"], sides["v1", "v0"]
    assert a.chain_id == b.chain_id and a.orientation_sign == -b.orientation_sign
    result = measure_chain_plane(context, (a, b))
    assert result.use_ids == (a.id, b.id)
    assert result.status == "COLLINEAR" and result.normal is None and result.extent > 0
    with pytest.raises(FrozenInstanceError):
        result.status = "PLANAR"


def test_closed_arc_and_its_offset_partner_are_not_coplanar():
    context = run_pass_0(make_cone_frustum_band_source())
    rings = [use for use in context.topology_snapshot.patch_chains.values()
             if len(context.geometry_facts.chain_facts[use.chain_id].segments) == 16]
    assert len(rings) == 2
    for ring in rings:
        result = measure_chain_plane(context, [ring])
        assert result.status == "PLANAR" and abs(result.normal[2]) == pytest.approx(1)
    assert measure_chain_plane(context, rings).status == "NONPLANAR"


@pytest.mark.parametrize("factor", [1e-4, 1.0, 1e4])
@pytest.mark.parametrize(("lift", "expected"), [(0.0, "PLANAR"), (0.01, "NONPLANAR")])
def test_all_interior_points_count_after_rotation_translation_and_rescaling(factor, lift, expected):
    source = make_single_pentagon_source(lift)

    def transform(x, y, z):
        return (1234 + factor * (x - z) / sqrt(2), -6789 + factor * y, factor * (x + z) / sqrt(2))

    vertices = {k: replace(v, position=transform(*v.position)) for k, v in source.vertices.items()}
    context = run_pass_0(replace(source, vertices=vertices))
    result = measure_chain_plane(context, context.topology_snapshot.patch_chains.values())
    assert result.status == expected and length(result.normal) == pytest.approx(1)
    assert result.roundoff == COLLINEAR_SINE * result.extent
    distances = [dot(v.position, result.normal) for v in vertices.values()]
    assert result.deviation == pytest.approx(max(abs(d - sum(distances) / 5) for d in distances), abs=1e-10)


def test_opposite_bends_cancelling_area_still_span_a_plane():
    source = make_single_pentagon_source()
    points = [(0, 0, 0), (1, 1, 0), (2, 0, 0), (3, -1, 0), (4, 0, 0)]
    vertices = {k: replace(source.vertices[k], position=p) for k, p in zip(source.vertices, points)}
    context = run_pass_0(replace(source, vertices=vertices))
    (use,) = context.topology_snapshot.patch_chains.values()
    assert context.geometry_facts.chain_facts[use.chain_id].chord_area_vector is None
    assert measure_chain_plane(context, [use]).status == "PLANAR"


def test_incomplete_or_degenerate_use_invalidates_even_a_planar_subset():
    context, sides = _cube()
    a, b, c = sides["v0", "v1"], sides["v1", "v2"], sides["v2", "v3"]
    assert measure_chain_plane(context, []).reason == "EMPTY_GROUP"
    assert measure_chain_plane(context, [a, b, replace(c, id="absent")]).reason == "UNKNOWN_OCCURRENCE"
    facts = dict(context.geometry_facts.chain_facts)
    chain = facts.pop(c.chain_id)
    for reason, replacement in (
        ("MISSING_CHAIN_GEOMETRY", None),
        ("INCOMPLETE_CHAIN_GEOMETRY", replace(chain, source_vertex_run=())),
        ("SEGMENT_MISMATCH", replace(chain, segments=(replace(chain.segments[0], segment_index=1),))),
        ("DEGENERATE_SEGMENT", replace(chain, segments=(replace(chain.segments[0], length=0.0),))),
    ):
        if replacement:
            facts[c.chain_id] = replacement
        broken = replace(context, geometry_facts=replace(context.geometry_facts, chain_facts=dict(facts)))
        result = measure_chain_plane(broken, [a, b, c])
        assert result.status == "UNRESOLVED" and result.reason == reason
        assert result.normal is None and result.use_ids == (a.id, b.id, c.id)
