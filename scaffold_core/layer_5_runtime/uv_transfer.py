"""
Layer: 5 - Runtime

Rules:
- The ONLY bpy write boundary in scaffold_core (G5a phase rule).
- write_pinned_uvs writes pinned skeleton UVs via bmesh in the mesh's
  current mode and calls no bpy operator; the artist runs U > Unwrap for the
  conformal fill, and Blender respects the pins it writes.
- Both writers roll back the active layer's UVs and loop flags on an
  exception or an unsuccessful unwrap, removing a layer created by the write.
- write_quilt_uvs (plan Slice AH) lays the quilts: it writes the same pins,
  sets the seam flags of the solved faces' edges to exactly the UV cut set
  of the solve (so each quilt is one chart), runs Blender's conformal unwrap
  on the solved faces and restores every seam flag and the vertex, edge and
  face selection in a finally block. The user's seams are never changed.
  From Object Mode it takes only the target object into Edit Mode (the
  unwrap operator needs Edit Mode and unwraps every object in it), writes
  the pins there and returns, restoring the object selection, the active
  object and the mesh's selection flags (saved before Edit Mode, which
  flushes them) also when the unwrap fails; from Edit Mode it calls no
  mode_set. It refuses before changing anything when the target is not
  visible or a solved face is hidden (the unwrap skips both), or another
  object is in Edit Mode. No other object's UVs change.
- After the unwrap, write_quilt_uvs restores the layout's scale of every
  chart (a connected set of solved faces under the cut set) that has fewer
  than two distinct pinned UV positions: Blender gives such a chart a scale
  of its own. The chart is scaled uniformly so that its UV area is its 3D
  area (bmesh, the mesh's own coordinates) times LAYOUT_UV_PER_MESH_UNIT
  squared, about its one pin (pinned loops are never written), otherwise
  about the centroid of its UVs. Charts with two or more distinct pins are
  never touched. No rotation, packing or translation: an unpinned chart
  stays where Blender put it, scaled about its centre, and may overlap
  another chart. A chart with zero UV or zero 3D area is left as it is and
  counted.
- An optional layout step receives the resulting solved face corners as
  plain data. It runs inside the same rollback scope, after seam restoration.
- measure_quilt_uvs checks the staged write in Object Mode, on the actual
  UV layer and Blender loop triangulation. It never changes the solve.
- bpy/bmesh are imported lazily inside the function so headless suites
  never load them.
"""

from __future__ import annotations

from array import array
from collections import defaultdict
from contextlib import contextmanager
from math import isfinite
from typing import Any, Callable, Iterable, Iterator

from scaffold_core.layer_5_runtime.axis_solve import _connected_groups
from scaffold_core.layer_5_runtime.pins import SolveResult
from scaffold_core.layer_5_runtime.uv_quality import IslandQuality, measure_uv_quality

# The pinned layout's scale. Layer 5 lays the Layer 2 lengths as they are,
# measured in the mesh's own coordinates (Layer 0 reads vertex.co), so one UV
# unit is one mesh unit; nothing in the solve scales them.
LAYOUT_UV_PER_MESH_UNIT = 1.0
# Two pinned UV positions closer than this count as one.
PIN_POSITION_TOLERANCE = 1e-6
_MAX_UV_F32 = float.fromhex("0x1.fffffep+127")
_FaceUVs = dict[str, tuple[tuple[float, float], ...]]
_Layout = Callable[[_FaceUVs], tuple[_FaceUVs, dict[str, Any]]]


def write_mark_uvs(uv_layer, edits):
    """Write only the active edit transaction's affected UV corners."""
    for loop, uv in edits:
        loop[uv_layer].uv = uv


def write_pinned_uvs(blender_context: Any, result: SolveResult) -> dict[str, Any]:
    """Write skeleton UVs + pin flags onto the active mesh (no operators)."""

    mesh_object = _resolve_mesh_object(blender_context)
    if mesh_object is None:
        raise ValueError("Active object is not a mesh; select the mesh and retry.")
    with _staged_pins(mesh_object, result) as (summary, _):
        return summary


@contextmanager
def _staged_pins(
    mesh_object: Any, result: SolveResult, *, preserve_flags: bool = False, reset_free: bool = False,
) -> Iterator[tuple[dict[str, Any], bytearray | None]]:
    """One rollback scope for the pin write and, for quilts, the unwrap and rescale."""

    import bmesh

    mesh = mesh_object.data
    edit = mesh_object.mode == "EDIT"
    bm = bmesh.from_edit_mesh(mesh) if edit else bmesh.new()
    try:
        if not edit:
            bm.from_mesh(mesh)
            bm.faces.ensure_lookup_table()
        # Edit BMesh indices can be stale. Snapshot, pins and unwrap must
        # agree on the source indices before reading the first solved loop.
        bm.faces.index_update()
        bm.verts.index_update()
        layers = bm.loops.layers
        active = layers.uv.active
        name = active.name if active is not None else None
        # No topology changes: the solved loops keep their order. Save two
        # float32 coordinates and one byte of flags per affected loop.
        coords = array("f")
        flags = bytearray()
        if active is None:
            initial_bools = set(layers.bool.keys())
        else:
            for item in _solved_uvs(bm, active, result):
                coords.extend(item.uv)
                flags.append(item.pin_uv | item.select << 1 | item.select_edge << 2)
        flushing = False
        try:
            if active is None and initial_bools:
                # A removed UV can leave its pin/select attributes. Reusing
                # their name would silently overwrite those existing flags.
                reserved = {key[4:] for key in initial_bools if key.startswith((".pn.", ".vs.", ".es."))}
                if reserved:
                    candidate, index = "Float2", 0
                    while candidate in reserved or candidate in mesh.attributes:
                        index += 1
                        candidate = f"Float2.{index:03d}"
                    layers.uv.new(candidate)
            summary = _write_pins(bm, result, reset_free=reset_free)
            flushing = True
            _flush_uvs(bmesh, mesh, bm, edit)
            yield summary, flags if preserve_flags else None
        except Exception:
            if not edit and not flushing:
                raise  # Only the private BMesh was touched.
            if edit:
                # A mode change can fail after Blender has already left Edit Mode.
                edit = mesh_object.mode == "EDIT"
                bm = bmesh.from_edit_mesh(mesh) if edit else bmesh.new()
                if not edit:
                    bm.from_mesh(mesh)
            bm.faces.index_update()
            layers = bm.loops.layers
            if name is None:
                if layers.uv.active is not None:
                    layers.uv.remove(layers.uv.active)
                # Removing a BMesh UV layer leaves its pin/select attributes behind.
                for key in set(layers.bool.keys()) - initial_bools:
                    layers.bool.remove(layers.bool[key])
            else:
                for i, item in enumerate(_solved_uvs(bm, layers.uv[name], result)):
                    item.uv = (coords[2 * i], coords[2 * i + 1])
                    _restore_uv_flags(item, flags[i])
            _flush_uvs(bmesh, mesh, bm, edit)
            raise
    finally:
        if not edit:
            bm.free()


def _solved_uvs(bm: Any, layer: Any, result: SolveResult) -> Iterator[Any]:
    for face in bm.faces:
        if f"f{face.index}" in result.patch_by_source_face:
            for loop in face.loops:
                yield loop[layer]


def _restore_uv_flags(item: Any, flags: int) -> None:
    item.pin_uv = bool(flags & 1)
    item.select = bool(flags & 2)
    item.select_edge = bool(flags & 4)


def _flush_uvs(bmesh: Any, mesh: Any, bm: Any, edit: bool) -> None:
    if edit:
        bmesh.update_edit_mesh(mesh)
    else:
        bm.to_mesh(mesh)
        mesh.update()


def _write_pins(bm: Any, result: SolveResult, *, reset_free: bool = False) -> dict[str, Any]:
    by_vertex_patch = {
        (vertex.vertex_id, vertex.patch_id): vertex for vertex in result.vertices
    }

    def _pinned_for(face_index: int, vertex_index: int, face_patch: str | None):
        # Only the loop's own occurrence: never another seam side's or patch's pin.
        corner = (f"f{face_index}", f"v{vertex_index}")
        return by_vertex_patch.get((result.vertex_by_face_corner.get(corner), face_patch))

    written = 0
    uv_layer = bm.loops.layers.uv.verify()
    for face in bm.faces:
        face_patch = result.patch_by_source_face.get(f"f{face.index}")
        if face_patch is None:
            continue  # outside the solved selection: never touch its loops
        for loop in face.loops:
            pinned = _pinned_for(face.index, loop.vert.index, face_patch)
            if pinned is None:
                loop[uv_layer].pin_uv = False
                if reset_free:
                    loop[uv_layer].uv = (0., 0.)
                continue
            loop[uv_layer].uv = pinned.uv
            loop[uv_layer].pin_uv = bool(pinned.pinned)
            written += 1

    return {
        "written_loops": written,
        "pinned_vertices": sum(1 for v in result.vertices if v.pinned),
        "residual_max": result.residual_max,
        "axis_parallel_violations": len(result.axis_parallel_violations),
        "next_step": "press U > Unwrap to fill the fabric (pins are respected)",
    }


def write_quilt_uvs(
    blender_context: Any, result: SolveResult, *, layout: _Layout | None = None,
) -> dict[str, Any]:
    """Write the pins, then lay each quilt as one chart by Blender's conformal unwrap.

    For the unwrap only, a solved face's edge is a seam exactly when it is a
    UV cut of the solve (SolveResult.uv_cut_source_edge_ids); the seams the
    tree stitched are not cuts. Every seam flag, and the vertex, edge and face
    selection, are restored afterwards, even when the unwrap fails. Between
    the unwrap and the restore, a chart with fewer than two distinct pins is
    given the layout's scale (see the module rules); the result counts the
    charts by pins and reports the rescaled charts' linear scale range.
    An optional layout receives UV pairs in polygon loop order keyed by
    solved face ID. It returns the same structure and a summary dict.
    """

    with staged_quilt_uvs(blender_context, result, layout=layout) as summary:
        return summary


def measure_quilt_uvs(mesh: Any, result: SolveResult, island_ids: Iterable[str]) -> dict[str, IslandQuality]:
    """Read back staged quilts after leaving Edit Mode, before accepting a join."""
    report, _ = _measure_charts(mesh, result, island_ids)
    return report


def check_wall_uvs(mesh, proposal, island_ids, info):
    """Compare the written quilts with their own Conformal fill before refinement."""
    saved = info.pop("_wall_fill", None)
    if (not saved or saved[0] is not proposal or mesh.uv_layers.active is None
            or mesh.uv_layers.active.name != saved[1]):
        raise ValueError("WALL_BELT_MISSING_FILL")
    report, reference = _measure_charts(mesh, proposal, island_ids, fill=saved[2])
    notes = []
    for island, q in report.items():
        parts = (v for p, v in reference.items() if proposal.assembly.island_by_patch_id[p] == island)
        if not q.improves_wall(parts):
            raise ValueError(f"WALL_BELT_INVALID_UV {island}")
        notes.append(f"WALL_BELT_VERIFIED {island} remaining face pairs {len(q.overlap_pairs)}")
    return notes


def _measure_charts(mesh, result, island_ids, *, fill=None):
    wanted = frozenset(island_ids)
    if not wanted:
        return {}, {}
    if mesh.is_editmode:
        raise ValueError("BEVEL_JOIN_EDIT_MODE requires Object Mode readback")
    layer = mesh.uv_layers.active
    if layer is None or len(layer.uv) != len(mesh.loops):
        raise ValueError("BEVEL_JOIN_MISSING_UVS active loop layer unavailable")
    try:
        islands = {f: result.assembly.island_by_patch_id[p] for f, p in result.patch_by_source_face.items()}
        faces = {f for f, island in islands.items() if island in wanted}
        if not wanted.issubset(islands.values()):
            raise ValueError("BEVEL_JOIN_MISSING_ISLAND no solved faces")
        _check_quilt_edges(mesh, layer.uv, islands, faces, result.uv_cut_source_edge_ids)
        mesh.calc_loop_triangles()
        remaining = {f: len(mesh.polygons[int(f[1:])].loop_indices) - 2 for f in faces}
        if fill is not None and (fill.keys() != faces or any(len(fill[f]) != remaining[f] + 2 for f in faces)):
            raise ValueError("WALL_BELT_FILL_SCOPE")
        raw = []

        def triangles():
            for tri in mesh.loop_triangles:
                face = f"f{tri.polygon_index}"
                if face in faces:
                    remaining[face] -= 1
                    vertices = tuple(mesh.loops[i].vertex_index for i in tri.loops)
                    xyz = tuple(tuple(mesh.vertices[v].co) for v in vertices)
                    uv = tuple(tuple(layer.uv[i].vector) for i in tri.loops)
                    if fill is not None:
                        # Use exactly the same Object Mode tessellation for both samples.
                        before = tuple(fill[face][v] for v in vertices)
                        raw.append((result.patch_by_source_face[face], face, xyz, before))
                    yield islands[face], face, xyz, uv

        report = measure_uv_quality(triangles(), track_pairs=fill is not None)
        reference = measure_uv_quality(raw, track_pairs=True) if fill is not None else {}
    except (KeyError, IndexError, AttributeError, TypeError) as exc:
        raise ValueError(f"BEVEL_JOIN_MISSING_DATA {exc}") from exc
    except ValueError as exc:
        if str(exc).startswith(("BEVEL_JOIN_", "WALL_BELT_")):
            raise
        raise ValueError(f"BEVEL_JOIN_INVALID_DATA {exc}") from exc
    if report.keys() != wanted or any(remaining.values()):
        raise ValueError("BEVEL_JOIN_MISSING_TRIANGLES incomplete tessellation")
    for island, quality in report.items():
        if quality.source_degenerate:
            raise ValueError(f"BEVEL_JOIN_SOURCE_DEGENERATE {island}")
    return report, reference


def refine_joined_uvs(mesh, result: SolveResult, guides, *, centered=False):
    """Refine approved quilts on the actual float32 map, keeping the sewn fill on rejection."""
    from scaffold_core.layer_5_runtime.uv_marks import solve_joined_guides

    if mesh.is_editmode or mesh.uv_layers.active is None:
        raise ValueError("JOINED_GUIDES_NEED_OBJECT_UVS")
    members = defaultdict(set)
    uses = {}
    for face in mesh.polygons:
        fid = f"f{face.index}"
        island = result.assembly.island_by_patch_id[result.patch_by_source_face[fid]]
        if island in guides:
            members[island].add(face.index)
            for i in face.loop_indices:
                uses[fid, f"e{mesh.loops[i].edge_index}"] = i
    groups, notes = {}, []
    for island, sides in guides.items():
        try:
            indices = tuple(tuple(uses[pair] for pair in side) for side in sides)
        except KeyError:
            notes.append(f"JOINED_GUIDES {island} REFUSED MISSING_SIDE")
            continue
        groups[island] = frozenset(members[island]), indices
    if not groups:
        return (), 0, tuple(notes)

    mesh.calc_loop_triangles()
    layer = mesh.uv_layers.active.uv
    before = tuple(tuple(item.vector) for item in layer)
    after, assignments, report = solve_joined_guides(
        tuple(tuple(v.co) for v in mesh.vertices), tuple(tuple(p.vertices) for p in mesh.polygons),
        tuple(tuple(t.loops) for t in mesh.loop_triangles), before, groups, centered=centered,
    )
    if not assignments:
        return (), 0, (*notes, *report)
    applied = {result.assembly.island_by_patch_id[result.patch_by_source_face[f"f{face}"]]
               for face, _, _ in assignments}
    changed = [i for i, point in enumerate(after) if point != before[i]]
    try:
        for i in changed:
            layer[i].vector = after[i]
        quality = measure_quilt_uvs(mesh, result, applied)
        if any(not q.valid for q in quality.values()):
            raise ValueError("BEVEL_JOIN_INVALID_GUIDES")
    except Exception as exc:
        for i in changed:
            layer[i].vector = before[i]
        if isinstance(exc, ValueError) and str(exc).startswith("BEVEL_JOIN_"):
            return (), 0, (*notes, f"JOINED_GUIDES ROLLBACK {exc}")
        raise
    return assignments, len(applied), (*notes, *report)


def _check_quilt_edges(mesh, uv, islands, faces, cuts):
    sides = defaultdict(list)
    for polygon in mesh.polygons:
        face = f"f{polygon.index}"
        if face in islands:
            indices = polygon.loop_indices
            for k, i in enumerate(indices):
                j = indices[(k + 1) % len(indices)]
                sides[mesh.loops[i].edge_index].append((face, i, j))

    def endpoints(i, j):
        return {mesh.loops[k].vertex_index: tuple(uv[k].vector) for k in (i, j)}

    links = [(f, f) for f in faces]
    for index, uses in sides.items():
        if len(uses) == 1 or not any(f in faces for f, _, _ in uses):
            continue
        edge = f"e{index}"
        if len(uses) != 2:
            raise ValueError(f"BEVEL_JOIN_NONMANIFOLD {edge}")
        (a, i, j), (b, x, y) = uses
        # Both loop ends must match exactly on this same physical edge.
        # UV coincidence elsewhere, including a stacked island, is allowed.
        sewn = endpoints(i, j) == endpoints(x, y)
        if edge not in cuts:
            if not sewn or islands[a] != islands[b]:
                raise ValueError(f"BEVEL_JOIN_BROKEN_EDGE {edge} {a} {b}")
            links.append((a, b))
        elif sewn:
            raise ValueError(f"BEVEL_JOIN_UNEXPECTED_STITCH {edge} {a} {b}")
    if len(_connected_groups(links)) != len({islands[f] for f in faces}):
        raise ValueError("BEVEL_JOIN_DISCONNECTED split chart")


def _apply_layout(bm, result, layout, *, constrained, strip_rows, summary, wall_islands=()):
    layer = bm.loops.layers.uv.active
    faces = {f"f{f.index}": f for f in bm.faces if f"f{f.index}" in result.patch_by_source_face}
    if faces.keys() != result.patch_by_source_face.keys():
        raise ValueError("UV_LAYOUT_INVALID: missing solved faces")
    uv = {key: tuple(tuple(loop[layer].uv) for loop in f.loops) for key, f in faces.items()}
    if constrained:
        from scaffold_core.layer_5_runtime.quilt_fill import refine_quilts
        bm.verts.index_update()
        vertices = {key: tuple(loop.vert.index for loop in f.loops) for key, f in faces.items()}
        if wall_islands:
            # Edit Mode loop indices do not survive a mode switch. Face + vertex
            # identifies the corner even where two sides of a cut share a vertex.
            summary["_wall_fill"] = result, layer.name, {
                f: dict(zip(vertices[f], uv[f], strict=True)) for f in faces
                if result.assembly.island_by_patch_id[result.patch_by_source_face[f]] in wall_islands
            }
        indices = {loop: i for f in faces.values() for i, loop in enumerate(f.loops)}
        triangles = defaultdict(list)
        for tri in bm.calc_loop_triangles():
            key = f"f{tri[0].face.index}"
            if key in faces:
                triangles[key].append(tuple(indices[loop] for loop in tri))
        assignments = []
        placed, report, summary["conformal"] = refine_quilts(
            result, vertices, [tuple(v.co) for v in bm.verts], triangles, uv, layout, strip_rows=strip_rows,
            assignments=assignments,
        )
        if assignments:
            summary["strip_marks"] = tuple(assignments)
        response = placed, report
    else:
        response = layout(uv)
    if not isinstance(response, tuple) or len(response) != 2 or not isinstance(response[1], dict):
        raise ValueError("UV_LAYOUT_INVALID: expected UVs and summary")
    placed, summary = response
    if not isinstance(placed, dict) or placed.keys() != faces.keys():
        raise ValueError("UV_LAYOUT_INVALID: changed face set")
    for key, face in faces.items():
        points = placed[key]
        if not isinstance(points, tuple) or len(points) != len(face.loops):
            raise ValueError(f"UV_LAYOUT_INVALID: changed loop count on {key}")
        for loop, point in zip(face.loops, points):
            if (not isinstance(point, tuple) or len(point) != 2
                    or not all(type(x) in (int, float) and abs(x) <= _MAX_UV_F32 for x in point)):
                raise ValueError(f"UV_LAYOUT_INVALID: invalid UV on {key}")
            loop[layer].uv = point
            if not all(map(isfinite, loop[layer].uv)):
                raise ValueError(f"UV_LAYOUT_INVALID: float32 overflow on {key}")
    return summary


@contextmanager
def staged_quilt_uvs(
    blender_context: Any, result: SolveResult, *, preserve_flags: bool = False, layout: _Layout | None = None,
    reset_free: bool = False, constrained: bool = False, strip_rows: bool = False,
    wall_islands: frozenset[str] = frozenset(),
) -> Iterator[dict[str, Any]]:
    """Yield in Edit Mode after unwrap. An exception rolls back the solved UVs.

    With preserve_flags the skeleton pins are temporary. Restore each solved
    loop's pin and UV selection before yielding, clearing them on a new layer.
    On a repeated fill of a new layer, reset_free discards coordinates left
    by the previous attempt on loops which now have no pin.
    The body must leave mesh topology, mode and the active UV layer intact.
    """

    import bpy
    import bmesh

    mesh_object = _resolve_mesh_object(blender_context)
    if mesh_object is None:
        raise ValueError("Active object is not a mesh; select the mesh and retry.")
    mesh = mesh_object.data
    view_layer = bpy.context.view_layer
    if wall_islands and not constrained:
        raise ValueError("WALL_BELT_MISSING_REFINEMENT")
    if not mesh_object.visible_get():
        # The unwrap operator skips an object that is not visible.
        raise RuntimeError(f"the target object is hidden; unhide it and retry: {mesh_object.name}")
    started_in_edit = mesh_object.mode == "EDIT"
    others = sorted(o.name for o in view_layer.objects if o != mesh_object and o.mode == "EDIT")
    if others:
        raise RuntimeError(
            "other objects are in Edit Mode and the unwrap would change their UVs too; "
            f"leave Edit Mode on them and retry: {', '.join(others[:5])}"
        )
    solved = {int(face_id[1:]) for face_id in result.patch_by_source_face}
    if started_in_edit:
        face_hidden = [face.hide for face in bmesh.from_edit_mesh(mesh).faces]
    else:
        face_hidden = [polygon.hide for polygon in mesh.polygons]
    hidden = sum(1 for index, hide in enumerate(face_hidden) if hide and index in solved)
    if hidden:
        # The unwrap skips hidden faces, so their charts would not be laid as one.
        raise RuntimeError(f"{hidden} solved faces are hidden; reveal them and retry")
    previous_active = view_layer.objects.active
    previous_selected = [o for o in view_layer.objects if o.select_get()]
    element_selection = None
    if not started_in_edit:
        # Entering Edit Mode flushes the selection, so the flags are saved here.
        element_selection = [
            _select_flags(items) for items in (mesh.vertices, mesh.edges, mesh.polygons)
        ]
    try:
        if not started_in_edit:
            # Only the target enters Edit Mode, so the unwrap sees no other object.
            for other in previous_selected:
                other.select_set(False)
            mesh_object.select_set(True)
            view_layer.objects.active = mesh_object
            _set_mode(bpy, mesh_object, "EDIT")
        # Pins are written in Edit Mode, the mode of the unwrap.
        with _staged_pins(mesh_object, result, preserve_flags=preserve_flags, reset_free=reset_free) as (summary, flags):
            summary.update(_unwrap_quilts(bpy, bmesh, mesh, result))
            if flags is not None or layout is not None or constrained:
                bm = bmesh.from_edit_mesh(mesh)
                bm.faces.index_update()
                if layout is not None or constrained:
                    report = _apply_layout(bm, result, layout, constrained=constrained,
                                           strip_rows=strip_rows, summary=summary, wall_islands=wall_islands)
                    if layout is not None:
                        summary["layout"] = report
                if flags is not None:
                    for i, item in enumerate(_solved_uvs(bm, bm.loops.layers.uv.active, result)):
                        _restore_uv_flags(item, flags[i] if flags else 0)
                _flush_uvs(bmesh, mesh, bm, True)
            yield summary
            if not started_in_edit:
                _set_mode(bpy, mesh_object, "OBJECT")  # Still inside the UV rollback scope.
    finally:
        if not started_in_edit:
            try:
                # After a failed write this is the first exit attempt. After
                # a failed exit it retries only if Blender is still editing.
                for attempt in range(2):
                    if mesh_object.mode == "OBJECT":
                        break
                    try:
                        _set_mode(bpy, mesh_object, "OBJECT")
                    except RuntimeError as exc:
                        if attempt and mesh_object.mode != "OBJECT":
                            raise RuntimeError(f"UV_MODE_RESTORE_FAILED: {exc}") from exc
                for items, flags in zip((mesh.vertices, mesh.edges, mesh.polygons), element_selection):
                    items.foreach_set("select", flags)
                mesh.update()
            finally:
                mesh_object.select_set(mesh_object in previous_selected)
                for other in previous_selected:
                    other.select_set(True)
                view_layer.objects.active = previous_active


def _set_mode(bpy: Any, obj: Any, mode: str) -> None:
    try:
        status = bpy.ops.object.mode_set(mode=mode)
    except Exception as exc:
        raise RuntimeError(f"UV_MODE_CHANGE_FAILED: {mode}: {exc}") from exc
    if "FINISHED" not in status or obj.mode != mode:
        raise RuntimeError(f"UV_MODE_CHANGE_FAILED: {mode}: {status}, got {obj.mode}")


def _unwrap_quilts(bpy: Any, bmesh: Any, mesh: Any, result: SolveResult) -> dict[str, Any]:
    """Seams to the cut set, conformal unwrap, loose charts rescaled, seams and selection restored (Edit Mode)."""

    cut = result.uv_cut_source_edge_ids
    solved = {int(face_id[1:]) for face_id in result.patch_by_source_face}
    bm = bmesh.from_edit_mesh(mesh)
    bm.edges.index_update()
    bm.faces.index_update()
    seams = [edge.seam for edge in bm.edges]
    selection = (
        [vertex.select for vertex in bm.verts],
        [edge.select for edge in bm.edges],
        [face.select for face in bm.faces],
    )
    cut_edges = 0
    try:
        for edge in bm.edges:
            if any(face.index in solved for face in edge.link_faces):
                edge.seam = f"e{edge.index}" in cut
                cut_edges += int(edge.seam)
        for face in bm.faces:
            face.select_set(face.index in solved)
        bmesh.update_edit_mesh(mesh)
        status = bpy.ops.uv.unwrap(method="CONFORMAL", fill_holes=False, margin=0.0)
        if "FINISHED" not in status:
            raise RuntimeError(f"UV_UNWRAP_FAILED: {status}")
        bm = bmesh.from_edit_mesh(mesh)
        rescale = _rescale_loose_charts(bm, solved, cut)
        bmesh.update_edit_mesh(mesh)
    finally:
        bm = bmesh.from_edit_mesh(mesh)
        for edge, seam in zip(bm.edges, seams):
            edge.seam = seam
        # bmesh's select flushes to shared elements: clear everything, then set
        # only the True flags, vertices, then edges, then faces.
        for items in (bm.verts, bm.edges, bm.faces):
            for item in items:
                item.select = False
        for items, flags in zip((bm.verts, bm.edges, bm.faces), selection):
            for item, flag in zip(items, flags):
                if flag:
                    item.select = True
        bmesh.update_edit_mesh(mesh)
        restored = sum(1 for edge, seam in zip(bm.edges, seams) if edge.seam != seam)
    return {
        "quilts": len(result.assembly.islands),
        "uv_cut_edges": cut_edges,
        "seam_flags_changed": restored,
        **rescale,
        "next_step": "quilts laid by the conformal unwrap; seams unchanged",
    }


def chart_rescale_factor(
    uv_area: float, area_3d: float, layout_scale: float = LAYOUT_UV_PER_MESH_UNIT
) -> float | None:
    """Linear factor that gives a chart of uv_area the UV area area_3d * layout_scale**2.

    None for a degenerate chart (no UV area or no 3D area): it is left alone.
    """

    if not (uv_area > 0.0 and area_3d > 0.0 and layout_scale > 0.0):
        return None
    return (area_3d / uv_area) ** 0.5 * layout_scale


def polygon_uv_area(points: list[tuple[float, float]]) -> float:
    """Unsigned shoelace area of one face's UV polygon."""

    count = len(points)
    return abs(sum(
        points[k][0] * points[(k + 1) % count][1] - points[(k + 1) % count][0] * points[k][1]
        for k in range(count)
    )) / 2.0


def _rescale_loose_charts(bm: Any, solved: set[int], cut: frozenset[str]) -> dict[str, Any]:
    """Give every chart with fewer than two distinct pinned UV positions the layout's scale."""

    bm.edges.index_update()
    bm.faces.index_update()
    uv_layer = bm.loops.layers.uv.verify()
    by_pins ={"0": 0, "1": 0, "2+": 0}
    rescaled = 0
    degenerate = 0
    before: list[float] = []
    after: list[float] = []
    seen: set[int] = set()
    for start in bm.faces:
        if start.index not in solved or start.index in seen:
            continue
        chart, stack = [], [start]
        seen.add(start.index)
        while stack:  # one chart: solved faces joined by an edge that is not a UV cut
            face = stack.pop()
            chart.append(face)
            for edge in face.edges:
                if f"e{edge.index}" in cut:
                    continue
                for other in edge.link_faces:
                    if other.index in solved and other.index not in seen:
                        seen.add(other.index)
                        stack.append(other)
        loops = [loop for face in chart for loop in face.loops]
        pins = [tuple(loop[uv_layer].uv) for loop in loops if loop[uv_layer].pin_uv]
        if any(
            max(abs(pin[0] - pins[0][0]), abs(pin[1] - pins[0][1])) > PIN_POSITION_TOLERANCE for pin in pins
        ):
            by_pins["2+"] += 1
            continue  # the pins hold this chart's scale
        by_pins["1" if pins else "0"] += 1
        area_3d = sum(face.calc_area() for face in chart)
        uv_area = sum(polygon_uv_area([tuple(loop[uv_layer].uv) for loop in face.loops]) for face in chart)
        factor = chart_rescale_factor(uv_area, area_3d)
        if factor is None:
            degenerate += 1
            continue
        if pins:
            pivot = pins[0]
        else:
            pivot = (
                sum(loop[uv_layer].uv[0] for loop in loops) / len(loops),
                sum(loop[uv_layer].uv[1] for loop in loops) / len(loops),
            )
        for loop in loops:
            if loop[uv_layer].pin_uv:
                continue  # a pin is never written
            u, v = loop[uv_layer].uv
            loop[uv_layer].uv = (pivot[0] + (u - pivot[0]) * factor, pivot[1] + (v - pivot[1]) * factor)
        rescaled += 1
        before.append((uv_area / area_3d) ** 0.5 / LAYOUT_UV_PER_MESH_UNIT)
        new_area = sum(polygon_uv_area([tuple(loop[uv_layer].uv) for loop in face.loops]) for face in chart)
        after.append((new_area / area_3d) ** 0.5 / LAYOUT_UV_PER_MESH_UNIT)
    return {
        "charts_by_pins": by_pins,
        "charts_rescaled": rescaled,
        "charts_degenerate": degenerate,
        "rescaled_scale_before": (min(before), max(before)) if before else None,
        "rescaled_scale_after": (min(after), max(after)) if after else None,
    }


def _select_flags(items: Any) -> list[bool]:
    flags = [False] * len(items)
    items.foreach_get("select", flags)
    return flags


def _resolve_mesh_object(blender_context: Any) -> Any:
    candidate = getattr(blender_context, "object", None)
    if candidate is not None and getattr(candidate, "type", None) == "MESH":
        return candidate
    for obj in getattr(blender_context, "selected_objects", ()):  # pragma: no cover
        if getattr(obj, "type", None) == "MESH":
            return obj
    return None
