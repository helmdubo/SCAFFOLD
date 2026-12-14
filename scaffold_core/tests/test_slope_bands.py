"""
Layer: tests

Rules:
- Exercise the paired rail proposal from synthetic source meshes.
- A proposed release must still face the ordinary stitch tests.
"""

from dataclasses import replace

import pytest

from scaffold_core.layer_5_runtime.islands import build_islands, compile_quilt_topology
from scaffold_core.layer_5_runtime.pins import solve_quilt_topology
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations, run_pass_2_features, run_pass_3_filters
from scaffold_core.pipeline.slope_bands import check_slope_frames, plan_slope_bands, slope_axes
from scaffold_core.tests.fixtures.quad_ladders import _mesh
from scaffold_core.user_filters.model import FilterOptions, SeamDirectiveKind


def _pitch(*, reverse=False, missing=False, scale=1., double=False, kink=False):
    positions = {}
    for i, (x, z) in enumerate(((0., 0.), (.15, .6), (.35, 1.), (1.35, 1.))):
        for tag, y, dz in (("a", 0., 2.), ("b", -4., 0.), ("c", 4., 0.)):
            positions[f"{tag}{i}"] = (scale * x, scale * y, scale * (z + dz))
    if kink:
        positions["b1"] = (.15 * scale, -3. * scale, .6 * scale)
    faces = [("a0", "b0", "c0")]
    seams = []
    for i in range(3):
        a, b, c = (f"{k}{i}" for k in "abc")
        d, e, f = (f"{k}{i+1}" for k in "abc")
        faces.extend(((b, a, d, e), (a, c, f, d)))
        seams.extend(((a, b), (a, c), (a, d)))
    if double:
        for key, (x, y, z) in tuple(positions.items()):
            if key != "c0":
                positions[key + "_"] = (x, y - 8. * scale, z)
        keys = {k: ("b0" if k == "c0" else k + "_") for k in positions}
        faces += [tuple(keys[k] for k in face) for face in faces[1:]]
        faces[0] = ("a0", "b0", "a0_", "b0_", "c0")
        seams += [tuple(keys[k] for k in seam) for seam in seams]
    if missing:
        seams.pop()
    if reverse:
        faces = [face[::-1] for face in reversed(faces)]
    source = _mesh("paired", positions, faces, seams)
    return run_pass_3_filters(run_pass_2_features(run_pass_1_relations(run_pass_0(source))),
                              FilterOptions((0., 0., 1.)))


@pytest.mark.parametrize("reverse,scale", [(False, 1.), (True, .1)])
def test_competing_contacts_move_to_both_longitudinal_rails(reverse, scale):
    context = _pitch(reverse=reverse, scale=scale)
    original = context.filter_snapshot
    trial, (band,) = plan_slope_bands(context)
    assert trial.topology_snapshot is context.topology_snapshot
    assert trial.filter_snapshot.patch_classes is original.patch_classes
    assert {d.chain_id for d in original.directives} == set(band.released_chain_ids)
    assert {d.chain_id for d in trial.filter_snapshot.directives} == set(band.split_chain_ids)
    assert all(d.kind is SeamDirectiveKind.SPLIT for d in trial.filter_snapshot.directives)
    assert len(set(band.patch_ids)) == 6 and band.centre_patch_id not in band.patch_ids

    def ends(edge_id):
        return frozenset(context.source_snapshot.edges[edge_id].vertex_ids)

    def path(chain_ids):
        return tuple(ends(context.topology_snapshot.chains[k].source_edge_ids[0]) for k in chain_ids)

    assert {path(row) for row in band.rail_paths} == {
        tuple(frozenset((f"a{i}", f"{k}{i}")) for i in range(3)) for k in "bc"
    }
    assert {ends(e) for e in band.axis_source_edge_ids} == {frozenset(("a2", k)) for k in ("b2", "c2")}
    assert set(path(band.split_chain_ids)) == {
        frozenset(("a0", "b0")), frozenset(("a0", "c0")),
        frozenset(("a0", "a1")), frozenset(("a1", "a2")),
    }
    assert set(path(band.stitch_chain_ids)) == {
        frozenset(("a1", "b1")), frozenset(("a1", "c1")),
        frozenset(("a2", "b2")), frozenset(("a2", "c2")), frozenset(("a2", "a3")),
    }
    topology = _topology(trial)
    assert topology.stitched_chain_ids == set(band.stitch_chain_ids)
    assert topology.uv_cut_source_edge_ids == set(band.split_source_edge_ids)
    assert slope_axes((band,), topology)
    assert plan_slope_bands(trial) == (trial, ())


def test_one_missing_ridge_or_no_filter_keeps_every_contact():
    context = _pitch(missing=True)
    assert len(context.filter_snapshot.directives) == 2
    assert plan_slope_bands(context) == (context, ())
    disabled = run_pass_3_filters(_pitch(), FilterOptions())
    assert plan_slope_bands(disabled) == (disabled, ())


def test_one_explicit_cut_protects_the_pair():
    context = _pitch()
    filters = context.filter_snapshot
    a, b = filters.directives
    protected = replace(filters, directives=(replace(a, rule="explicit cut"), b))
    context = replace(context, filter_snapshot=protected)
    assert plan_slope_bands(context) == (context, ())


@pytest.mark.parametrize("kind", (SeamDirectiveKind.JOIN, SeamDirectiveKind.SPLIT))
def test_user_decision_at_a_transverse_contact_protects_the_whole_band(kind):
    context = _pitch()
    filters = context.filter_snapshot
    seam = next(a for a in context.relation_snapshot.patch_adjacencies.values()
                if set(context.geometry_facts.chain_facts[a.chain_id].source_vertex_run) == {"a1", "a2"})
    explicit = replace(filters.directives[0], chain_id=seam.chain_id, first_patch_id=seam.first_patch_id,
                       second_patch_id=seam.second_patch_id, kind=kind, rule="artist")
    protected = replace(context, filter_snapshot=replace(filters, directives=(*filters.directives, explicit)))
    assert plan_slope_bands(protected) == (protected, ())


def test_topology_and_filter_agreement_cannot_replace_a_missing_rail_direction():
    context = _pitch(kink=True)
    regular = _pitch()
    assert context.topology_snapshot == regular.topology_snapshot
    assert context.filter_snapshot.directives == regular.filter_snapshot.directives
    assert plan_slope_bands(context) == (context, ())


def test_a_shared_centre_rejects_both_proposals_with_evidence():
    context = _pitch(double=True)
    trial, bands = plan_slope_bands(context)
    assert not bands
    assert trial.filter_snapshot.directives == context.filter_snapshot.directives
    notes = [d for d in trial.diagnostics.diagnostics if d.code == "SLOPE_BAND_AMBIGUOUS"]
    assert len(notes) == 2
    assert notes[0].entity_ids[0] == notes[1].entity_ids[0]
    assert notes[0].evidence["rail_paths"] != notes[1].evidence["rail_paths"]


def _topology(context):
    return compile_quilt_topology(context.topology_snapshot, build_islands(context))


def test_axis_requires_the_actual_longitudinal_tree_and_cuts():
    context = _pitch()
    trial, bands = plan_slope_bands(context)
    band, = bands
    baseline = _topology(context)
    assert slope_axes((), baseline) == {}
    with pytest.raises(ValueError, match="SLOPE_BAND_CENTRE_ATTACHED"):
        slope_axes(bands, baseline)

    topology = _topology(trial)
    island = topology.assembly.island_by_patch_id[band.patch_ids[0]]
    assert slope_axes(bands, topology) == {island: band.axis_source_edge_ids}
    with pytest.raises(ValueError, match="SLOPE_BAND_MEMBERSHIP"):
        slope_axes((replace(band, patch_ids=band.patch_ids[:-1]),), topology)
    with pytest.raises(ValueError, match="SLOPE_BAND_SPLIT_MISMATCH"):
        slope_axes(bands, replace(topology, uv_cut_source_edge_ids=frozenset()))
    with pytest.raises(ValueError, match="SLOPE_BAND_STITCH_MISMATCH"):
        slope_axes(bands, replace(topology, stitched_chain_ids=frozenset()))

    result = solve_quilt_topology(trial, topology)
    assert result.assembly is topology.assembly
    assert check_slope_frames(bands, result) is None
    for field in ("seam_length_mismatches", "axis_parallel_violations"):
        invalid = replace(result, **{field: ("mismatch",)})
        assert check_slope_frames((), invalid) is None
        with pytest.raises(ValueError, match="SLOPE_BAND_INVALID_SKELETON"):
            check_slope_frames(bands, invalid)
    centre = result.assembly.island_by_patch_id[band.centre_patch_id]
    for target, field in ((island, "rail_frame_conflicts"), (centre, "node_frame_mismatches")):
        conflicting = tuple(replace(s, **{field: ("conflict",)}) if s.island_id == target else s
                            for s in result.skeletons)
        with pytest.raises(ValueError, match="SLOPE_BAND_FRAME_CONFLICT"):
            check_slope_frames(bands, replace(result, skeletons=conflicting))
    with pytest.raises(ValueError, match="SLOPE_BAND_FRAME_CONFLICT"):
        check_slope_frames(bands, replace(result, skeletons=()))
