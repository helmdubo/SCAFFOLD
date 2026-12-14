"""
Layer: tests

Rules:
- Read original patch and use IDs through the real pipeline.
- Compatible observations can coexist. A measured contradiction stays visible.
"""

from dataclasses import replace
import json
from math import cos, pi, sin, sqrt

import pytest

from scaffold_core.layer_4_features.model import FeatureOptions
from scaffold_core.pipeline.chain_relations import chain_relations
from scaffold_core.pipeline.inspection import inspect_chain_structure
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features
from scaffold_core.pipeline.patch_traits import patch_traits
from scaffold_core.tests.fixtures.chain_shape_surfaces import make_cone_frustum_band_source
from scaffold_core.tests.fixtures.quad_ladders import _mesh
from scaffold_core.tests.fixtures.strip_patches import (
    make_cut_annulus_source, make_flat_strip_with_flaps_source, make_square_with_hole_source,
)
from scaffold_core.tests.test_belt_openings import _window as bevel_window
from scaffold_core.tests.test_loop_sides import _window


def _context(source):
    return run_pass_1_relations(run_pass_0(source))


def _rows(context, binding=None):
    structure = inspect_chain_structure(context, binding)
    relations = chain_relations(context, structure, binding)
    rows = patch_traits(context, structure, binding, relations)
    assert rows.keys() == context.topology_snapshot.patches.keys()
    assert all(tuple(row["evidence"]) == row["tags"] for row in rows.values())
    json.dumps(rows, allow_nan=False)
    return rows


@pytest.mark.parametrize("taper,shear,shape", [(0., 0., "RECTANGLE"), (.01, 0., "TRAPEZOID"), (0., .01, None)])
def test_wall_shape_is_not_copied_from_its_rectangular_window(taper, shear, shape):
    context = _window(taper=taper, shear=shear)
    wall, = [p for p in context.topology_snapshot.patches.values() if len(p.loop_ids) == 2]
    row = _rows(context)[wall.id]
    expected = {"PLANAR", "PLANAR_WITH_OPENINGS"}
    assert set(row["tags"]) == (expected | {shape} if shape else expected)
    outline = row["evidence"]["PLANAR_WITH_OPENINGS"]
    assert {outline["outer"], *outline["openings"]} == set(wall.loop_ids)
    if shape:
        data = row["evidence"][shape]
        assert data["loop"] == outline["outer"]
        if taper:
            assert data["basis"] == "PARALLEL_BASES"
            assert set(data["bases"]) <= set(data["uses"])
    else:
        assert "NOT_ALL_RIGHT" in row["ambiguities"]


def test_coalesced_rectangle_preserves_its_single_use_and_rejects_a_domed_interior():
    source = make_square_with_hole_source()
    row, = _rows(_context(source)).values()
    assert set(row["tags"]) == {"PLANAR", "PLANAR_WITH_OPENINGS", "RECTANGLE"}
    assert len(row["evidence"]["RECTANGLE"]["uses"]) == 1

    points = {"a": (0., 0., 0.), "b": (2., 0., 0.), "c": (1.9, 1., 0.), "d": (0., 1., 0.)}
    flat, = _rows(_context(_mesh("taper", points, [tuple("abcd")]))).values()
    assert set(flat["tags"]) == {"PLANAR", "TRAPEZOID"}
    points["p"] = (1., .5, .25)
    dome = _mesh("dome", points, [tuple(pair + "p") for pair in ("ab", "bc", "cd", "da")])
    raised, = _rows(_context(dome)).values()
    assert not raised["tags"] and raised["ambiguities"]


def test_surface_trapezoid_measures_the_outline_on_a_folded_surface():
    source = make_flat_strip_with_flaps_source(lambda s, t: (2*s, (1-.01*s)*t), columns=8, rows=1)

    def fold(x, y, z):
        return cos(x)*(1+z), sin(x)*(1+z), y

    vertices = {k: replace(v, position=fold(*v.position)) for k, v in source.vertices.items()}
    context = _context(replace(source, vertices=vertices))
    row = _rows(context)["patch:seed:f0_0"]
    assert row["tags"] == ("TRAPEZOID",)
    assert row["evidence"]["TRAPEZOID"]["basis"] == "SURFACE_TRAPEZOID"


def test_strip_is_a_rail_observation_with_no_dependency_on_straightening():
    context = _context(make_cut_annulus_source())
    row, = _rows(context).values()
    assert set(row["tags"]) == {"PLANAR", "STRIP"}
    strip = row["evidence"]["STRIP"]
    assert sorted(strip["rails"] + strip["ends"]) == sorted(context.topology_snapshot.patch_chains)
    for flag in (False, True):
        observed, = _rows(run_pass_2_features(context, FeatureOptions(straighten_strips=flag))).values()
        assert observed == row

    lens = make_flat_strip_with_flaps_source(lambda s, t: (4*s, (t-.5)*(1 + sin(pi*s))), 12, 1)
    assert "STRIP" not in _rows(_context(lens))["patch:seed:f0_0"]["tags"]


def test_missing_chain_facts_stay_local_to_the_affected_boundary():
    context = _context(make_cut_annulus_source())
    facts = context.geometry_facts
    remaining = dict(facts.chain_facts)
    remaining.pop(next(iter(remaining)))
    broken = replace(context, geometry_facts=replace(facts, chain_facts=remaining))
    row, = _rows(broken).values()
    assert row["tags"] == ("PLANAR",)
    assert row["ambiguities"] == ("SIDE_INCOMPLETE",)


@pytest.mark.parametrize("radius,expected", [(1., "CYLINDRICAL"), (2., "CONICAL")])
def test_circular_profile_is_independent_of_the_cut_and_surface_shape(radius, expected):
    tube = make_cone_frustum_band_source(bottom_radius=radius)
    cut, = _rows(_context(tube)).values()
    closed, = _rows(_context(replace(tube, marks=()))).values()
    assert set(cut["tags"]) == {expected, "RECTANGLE" if radius == 1. else "STRIP"}
    assert set(closed["tags"]) == {expected, "BAND"}
    assert closed["evidence"][expected]["radius_max"] == pytest.approx(radius)
    assert closed["evidence"][expected]["radius_min"] == pytest.approx(1.)


def _column(radii, *, twist=0., squash=1.):
    points, faces = {}, []
    for i, radius in enumerate(radii):
        for j in range(12):
            angle = j*pi/6 + i*twist
            points[f"v{i}_{j}"] = (float(i), radius*cos(angle), squash*radius*sin(angle))
            if i:
                k = (j+1) % 12
                faces.append((f"v{i-1}_{j}", f"v{i-1}_{k}", f"v{i}_{k}", f"v{i}_{j}"))
    return _mesh("column", points, faces)


def test_all_sections_participate_in_the_radius_evidence():
    row, = _rows(_context(_column([1., .75, 1.]))).values()
    assert set(row["tags"]) == {"BAND", "VARIABLE_RADIUS"}
    assert row["evidence"]["VARIABLE_RADIUS"]["sections"] == 3
    assert "NO_UNIFORM_CONE" in row["ambiguities"]
    uniform, = _rows(_context(_column([1., .75, .5]))).values()
    assert set(uniform["tags"]) == {"BAND", "CONICAL"}


@pytest.mark.parametrize("half_width", [4., 400.])
@pytest.mark.parametrize("top_scale", [1., .5])
def test_cyclic_rectangle_does_not_prove_a_cylinder_or_cone(half_width, top_scale):
    corners = [(half_width, 1.), (half_width, -1.), (-half_width, -1.), (-half_width, 1.)]
    points = {f"v{z}_{j}": (s * x, s * y, float(z))
              for z, s in enumerate((1., top_scale)) for j, (x, y) in enumerate(corners)}
    faces = [(f"v0_{j}", f"v0_{k}", f"v1_{k}", f"v1_{j}") for j, k in enumerate((1, 2, 3, 0))]
    row, = _rows(_context(_mesh("rectangular_tube", points, faces))).values()
    assert row["tags"] == ("BAND",)


def _extruded_section(samples):
    source = make_flat_strip_with_flaps_source(lambda s, t: (4*s, t), 4, 1)

    def bend(x, y, z):
        along, height = samples[int(x)]
        return along, y, z + height

    vertices = {k: replace(v, position=bend(*v.position)) for k, v in source.vertices.items()}
    return _rows(_context(replace(source, vertices=vertices)))["patch:seed:f0_0"]


@pytest.mark.parametrize("samples", [
    tuple(enumerate((0., .02, -.02, .02, 0.))),        # Alternating turns.
    tuple(enumerate((0., .02, .025, .02, 0.))),       # One turning sense, poor shallow fit.
    tuple(enumerate((0., .0001, .00015, .0001, 0.))),
    tuple((cos(t), sin(t)) for t in (0., .2, .1, .4, .6)),  # Exact circle, wrong order.
])
def test_shallow_bends_and_backtracking_do_not_prove_a_cylinder(samples):
    assert _extruded_section(samples)["tags"] == ("RECTANGLE",)


def test_well_sampled_shallow_arc_still_supports_a_cylinder():
    samples = [(x, 1000. - sqrt(1000.**2 - (x - 2)**2)) for x in range(5)]
    row = _extruded_section(samples)
    assert row["evidence"]["CYLINDRICAL"]["radius_max"] == pytest.approx(1000.)


def _clipped_profile(columns):
    source = make_flat_strip_with_flaps_source(lambda s, t: (s, t), columns, 2)

    def bend(s, t, z):
        radius = (.8 if s in (0., 1.) else 1. + abs(.5 - t)) + z
        return radius * cos(pi * s), radius * sin(pi * s), t

    vertices = {k: replace(v, position=bend(*v.position)) for k, v in source.vertices.items()}
    return _rows(_context(replace(source, vertices=vertices)))["patch:seed:f0_0"]


@pytest.mark.parametrize("remaining", [3, 4])
def test_clipped_ends_cannot_leave_an_underdetermined_section(remaining):
    row = _clipped_profile(remaining + 1)
    assert not {"VARIABLE_RADIUS", "CONICAL", "CYLINDRICAL"}.intersection(row["tags"])


def test_longitudinal_cut_is_visible_in_the_evidence_of_a_variable_profile():
    row = _clipped_profile(12)
    assert set(row["tags"]) == {"STRIP", "VARIABLE_RADIUS"}
    profile = row["evidence"]["VARIABLE_RADIUS"]
    assert set(profile["clipped_ends"]) == set(row["evidence"]["STRIP"]["ends"])
    assert profile["radius_linearity_error"] == pytest.approx(.5)


@pytest.mark.parametrize("kwargs", [dict(twist=.2), dict(squash=.75)])
def test_a_twist_or_an_ellipse_does_not_prove_a_cylinder(kwargs):
    row, = _rows(_context(_column([1., 1.], **kwargs))).values()
    assert row["tags"] == ("BAND",)


def test_bound_bevels_keep_their_own_geometry_and_original_binding_indices():
    context, binding = bevel_window(with_binding=True)
    rows = _rows(context, binding)
    assert rows == patch_traits(context, inspect_chain_structure(context, binding), binding)
    assert sum("PLANAR_WITH_OPENINGS" in row["tags"] for row in rows.values()) == 2
    for i, strip in enumerate(binding.strips):
        row = rows[strip.patch.id]
        assert {"BEVEL_STRIP", "RECTANGLE"} <= set(row["tags"])
        assert row["evidence"]["BEVEL_STRIP"] == dict(source="BINDING", index=i)
    for i, patch in enumerate(binding.junctions):
        row = rows[patch.id]
        assert set(row["tags"]) == {"PLANAR", "BEVEL_JUNCTION"}
        assert row["evidence"]["BEVEL_JUNCTION"]["index"] == i
