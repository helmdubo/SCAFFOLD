"""
Layer: tests

Rules:
- Rebuild topology after permuting the source, without modifying either snapshot.
- Check structural keys and side lookup independently of the generated IDs.
"""

from dataclasses import replace

import pytest

from scaffold_core.pipeline.passes import run_pass_0
from scaffold_core.pipeline.structural_identity import build_structural_identity
from scaffold_core.tests.fixtures.bevel_patches import make_corner_bevel_source
from scaffold_core.tests.fixtures.closed_shared_loop import make_closed_shared_boundary_loop_source
from scaffold_core.tests.fixtures.cylinder_tube import make_cylinder_tube_without_caps_with_one_seam_source
from scaffold_core.tests.fixtures.l_shape import make_two_patch_source_with_two_edge_seam_run
from scaffold_core.tests.fixtures.non_manifold import make_three_quad_non_manifold_source
from scaffold_core.tests.fixtures.quad_ladders import make_mobius_quad_strip_source
from scaffold_core.tests.fixtures.single_patch import make_single_quad_source
from scaffold_core.tests.fixtures.strip_patches import make_square_with_hole_source


def _ids(source):
    return {v: i for i, v in enumerate(source.vertices, 1)}


def _index(source, ids=None):
    return build_structural_identity(
        source, run_pass_0(source).topology_snapshot, "mesh", _ids(source) if ids is None else ids,
    )


def test_two_edge_shared_chain_resolves_each_direction_on_either_segment():
    index = _index(make_two_patch_source_with_two_edge_seam_run())
    left = index.resolve_side(2, 3)
    right = index.resolve_side(3, 2)
    assert left == index.resolve_side(3, 4)
    assert right == index.resolve_side(4, 3)
    shared = ((2, 3), (3, 4))
    assert index.patch_chains[left] == (((1, 2, 3, 4, 5),), shared, (2, 3))
    assert index.patch_chains[right] == (((2, 6, 7, 4, 3),), shared, (3, 2))


def test_span_distinguishes_parts_of_a_use_and_keeps_the_side_of_a_shared_chain():
    index = _index(make_two_patch_source_with_two_edge_seam_run())
    left, right = index.resolve_side(2, 3), index.resolve_side(3, 2)
    shared = ((2, 3), (3, 4))
    assert index.resolve_span(iter(shared)) == (left, shared)
    assert index.resolve_span([(4, 3), (3, 2)]) == (right, shared)
    assert index.resolve_span([(3, 2)]) == (right, ((2, 3),))
    assert index.resolve_span([(4, 3)]) == (right, ((3, 4),))


def test_span_crosses_cycle_start_in_both_directions_and_survives_reindexing():
    source = make_closed_shared_boundary_loop_source()
    before = _index(source)
    after = _index(*_permuted(source, _ids(source)))
    for index in (before, after):
        a, b = index.resolve_side(1, 2), index.resolve_side(2, 1)
        subset = ((1, 2), (1, 4))
        assert index.resolve_span([(4, 1), (1, 2)]) == (a, subset)
        assert index.resolve_span([(2, 1), (1, 4)]) == (b, subset)
        assert index.resolve_span([(3, 4), (4, 1), (1, 2), (2, 3)]) == (a, index.patch_chains[a][1])


@pytest.mark.parametrize(("pairs", "reason"), [
    ([], "SPAN_EMPTY"),
    ([(2, 3, 4)], "SPAN_INVALID"),
    ([(2, 3), (3, 2)], "SPAN_REPEATED_EDGE"),
    ([(1, 2), (2, 3)], "SPAN_MULTIPLE_USES"),
    ([(3, 4), (2, 3)], "SPAN_DISCONNECTED"),
    ([(2, 1)], "SIDE_MISSING"),
])
def test_span_refusals(pairs, reason):
    index = _index(make_two_patch_source_with_two_edge_seam_run())
    with pytest.raises(ValueError, match=reason):
        index.resolve_span(pairs)


def test_span_cannot_jump_at_a_revisited_source_vertex():
    source = make_square_with_hole_source()

    def pinch(row):
        return replace(row, vertex_ids=tuple("g00" if v == "g33" else v for v in row.vertex_ids))

    index = _index(replace(source, edges={e: pinch(row) for e, row in source.edges.items()},
                           faces={f: pinch(row) for f, row in source.faces.items()}))
    assert index.resolve_side(15, 1) == index.resolve_side(1, 5)
    with pytest.raises(ValueError, match="SPAN_OUT_OF_ORDER"):
        index.resolve_span([(15, 1), (1, 5)])
    assert index.resolve_span([(15, 1), (1, 12)])[1] == ((1, 12), (1, 15))


def test_self_seam_has_two_different_keys_on_one_patch_and_one_chain():
    index = _index(make_cylinder_tube_without_caps_with_one_seam_source())
    a = index.patch_chains[index.resolve_side(1, 5)]
    b = index.patch_chains[index.resolve_side(5, 1)]
    assert a[:2] == b[:2]
    assert (a[2], b[2]) == ((1, 5), (5, 1))


def test_flipping_both_self_seam_signs_cannot_exchange_the_uses():
    source = make_cylinder_tube_without_caps_with_one_seam_source()
    model = run_pass_0(source).topology_snapshot
    ids = _ids(source)
    index = build_structural_identity(source, model, "mesh", ids)
    uses = dict(model.patch_chains)
    for uid in (index.resolve_side(1, 5), index.resolve_side(5, 1)):
        uses[uid] = replace(uses[uid], orientation_sign=-uses[uid].orientation_sign)
    with pytest.raises(ValueError, match="PATCH_CHAIN_ENDPOINT_MISMATCH"):
        build_structural_identity(source, replace(model, patch_chains=uses), "mesh", ids)


def test_closed_chain_use_may_rotate_only_to_a_vertex_on_that_chain():
    source = make_closed_shared_boundary_loop_source()
    model = run_pass_0(source).topology_snapshot
    index = build_structural_identity(source, model, "mesh", _ids(source))
    uses = dict(model.patch_chains)
    uid = index.resolve_side(2, 1)
    use = uses[uid]
    chain = model.chains[use.chain_id]
    assert use.start_vertex_id == use.end_vertex_id != chain.start_vertex_id
    uses[uid] = replace(use, start_vertex_id="vertex:v4", end_vertex_id="vertex:v4")
    with pytest.raises(ValueError, match="PATCH_CHAIN_ENDPOINT_MISMATCH"):
        build_structural_identity(source, replace(model, patch_chains=uses), "mesh", _ids(source))


def test_hole_has_its_own_closed_chain_and_no_reverse_side():
    source = make_square_with_hole_source()
    index = _index(source)
    outer = index.patch_chains[index.resolve_side(1, 5)]
    inner = index.patch_chains[index.resolve_side(6, 7)]
    assert outer[0] == inner[0] == tuple(sorted(index.faces.values()))
    assert (len(outer[1]), len(inner[1])) == (12, 4)
    with pytest.raises(ValueError, match="SIDE_MISSING"):
        index.resolve_side(7, 6)
    with pytest.raises(ValueError, match="SIDE_MISSING"):
        index.resolve_side(2, 6)  # Interior edge, no use in either loop.


def test_selection_border_has_only_the_selected_side():
    source = replace(make_two_patch_source_with_two_edge_seam_run(), selected_face_ids=("f1",), marks=())
    index = _index(source)
    assert index.patch_chains[index.resolve_side(3, 2)][0] == (index.faces["f1"],)
    with pytest.raises(ValueError, match="SIDE_MISSING"):
        index.resolve_side(2, 3)


def test_reversing_a_face_reverses_the_boundary_and_changes_its_key():
    source = make_single_quad_source()
    face = replace(source.faces["f0"], vertex_ids=("v0", "v3", "v2", "v1"),
                   edge_ids=("e3", "e2", "e1", "e0"))
    forward = _index(source)
    reverse = _index(replace(source, faces={"f0": face}))
    assert forward.edges == reverse.edges
    assert forward.faces["f0"] == (1, 2, 3, 4)
    assert reverse.faces["f0"] == (1, 4, 3, 2)
    assert reverse.patch_chains[reverse.resolve_side(2, 1)][2] == (2, 1)
    with pytest.raises(ValueError, match="SIDE_MISSING"):
        reverse.resolve_side(1, 2)


def _permuted(source, ids):
    vertices = {v: f"new_v{i}" for i, v in enumerate(reversed(source.vertices))}
    edges = {e: f"new_e{i}" for i, e in enumerate(reversed(source.edges))}
    faces = {}
    for i, f in enumerate(reversed(source.selected_face_ids)):
        face = source.faces[f]
        faces[f"new_f{i}"] = replace(
            face, id=f"new_f{i}",
            vertex_ids=tuple(vertices[v] for v in face.vertex_ids[1:] + face.vertex_ids[:1]),
            edge_ids=tuple(edges[e] for e in face.edge_ids[1:] + face.edge_ids[:1]),
        )
    renamed = replace(
        source, id="renamed",
        vertices={new: replace(source.vertices[v], id=new) for v, new in vertices.items()},
        edges={new: replace(source.edges[e], id=new,
                            vertex_ids=tuple(vertices[v] for v in reversed(source.edges[e].vertex_ids)))
               for e, new in edges.items()},
        faces=faces, selected_face_ids=tuple(faces),
        marks=tuple(replace(mark, target_id=edges[mark.target_id]) for mark in source.marks),
    )
    return renamed, {new: ids[v] for v, new in vertices.items()}


@pytest.mark.parametrize("make", [
    make_two_patch_source_with_two_edge_seam_run,
    make_closed_shared_boundary_loop_source,
    make_cylinder_tube_without_caps_with_one_seam_source,
    make_square_with_hole_source,
    lambda: make_corner_bevel_source(rows=3),
    lambda: make_corner_bevel_source(rows=3, concave=True),
])
def test_keys_survive_renaming_reindexing_face_rotation_and_edge_reversal(make):
    source = make()
    ids = {v: 1000 - 7 * i for i, v in enumerate(source.vertices)}
    before = _index(source, ids)
    after = _index(*_permuted(source, ids))
    assert before.mesh_id == after.mesh_id == "mesh"
    assert set(before.patch_chains).isdisjoint(after.patch_chains)
    for field in ("faces", "edges", "patches", "chains", "patch_chains"):
        assert sorted(getattr(before, field).values()) == sorted(getattr(after, field).values())
    for key in before.patch_chains.values():
        assert after.patch_chains[after.resolve_side(*key[2])] == key


def test_non_manifold_ambiguous_direction_never_chooses_the_first_use():
    index = _index(make_three_quad_non_manifold_source())
    with pytest.raises(ValueError, match="SIDE_AMBIGUOUS"):
        index.resolve_side(1, 2)
    with pytest.raises(ValueError, match="SIDE_AMBIGUOUS"):
        index.resolve_span([(1, 2)])
    assert index.patch_chains[index.resolve_side(2, 1)][0] == (index.faces["f1"],)


def test_degraded_loops_are_refused_in_both_face_orders():
    source = make_mobius_quad_strip_source()
    for order in (source.selected_face_ids, tuple(reversed(source.selected_face_ids))):
        with pytest.raises(ValueError, match="BOUNDARY_LOOP_DEGRADED"):
            _index(replace(source, selected_face_ids=order))


def test_identity_is_read_only_and_checks_namespace_and_vertex_coverage():
    source = make_single_quad_source()
    model = run_pass_0(source).topology_snapshot
    ids = _ids(source)
    index = build_structural_identity(source, model, "mesh", ids)
    with pytest.raises(TypeError):
        index.edges["e0"] = (2, 8)
    with pytest.raises(ValueError, match="MESH_ID_INVALID"):
        build_structural_identity(source, model, "", ids)
    with pytest.raises(ValueError, match="VERTEX_ID_COVERAGE_MISMATCH"):
        build_structural_identity(source, model, "mesh", {"v0": 1})
    with pytest.raises(ValueError, match="VERTEX_ID_COLLISION"):
        build_structural_identity(source, model, "mesh", dict(ids, v0=2))
    with pytest.raises(ValueError, match="VERTEX_ID_INVALID"):
        build_structural_identity(source, model, "mesh", dict(ids, v0=True))
    with pytest.raises(ValueError, match="SIDE_INVALID"):
        index.resolve_side(True, 2)


def test_duplicate_source_keys_and_incomplete_topology_are_refused():
    source = make_single_quad_source()
    model = run_pass_0(source).topology_snapshot
    ids = _ids(source)
    edge = replace(source.edges["e0"], id="copy", vertex_ids=("v1", "v0"))
    face = replace(source.faces["f0"], id="copy")
    with pytest.raises(ValueError, match="EDGE_KEY_COLLISION"):
        build_structural_identity(replace(source, edges=dict(source.edges, copy=edge)), model, "mesh", ids)
    with pytest.raises(ValueError, match="FACE_KEY_COLLISION"):
        build_structural_identity(replace(source, faces=dict(source.faces, copy=face)), model, "mesh", ids)
    for field, reason in (("patches", "PATCH_COVERAGE_INCOMPLETE"),
                          ("chains", "CHAIN_COVERAGE_INCOMPLETE"),
                          ("patch_chains", "PATCH_CHAIN_COVERAGE_MISMATCH")):
        with pytest.raises(ValueError, match=reason):
            build_structural_identity(source, replace(model, **{field: {}}), "mesh", ids)


def test_stale_loop_membership_and_inconsistent_winding_are_refused():
    source = make_single_quad_source()
    model = run_pass_0(source).topology_snapshot
    (use,) = model.patch_chains.values()
    for damaged, reason in (
        (replace(use, position_in_loop=1), "PATCH_CHAIN_LOOP_MISMATCH"),
        (replace(use, orientation_sign=-use.orientation_sign), "PATCH_CHAIN_COVERAGE_MISMATCH"),
    ):
        with pytest.raises(ValueError, match=reason):
            build_structural_identity(source, replace(model, patch_chains={use.id: damaged}), "mesh", _ids(source))
