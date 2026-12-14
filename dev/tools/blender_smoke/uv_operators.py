"""
Layer: dev tooling

Rules:
- Run with blender -b --factory-startup --disable-autoexec --python-exit-code 5 --python uv_operators.py.
- Exercise the registered debug add-on through bpy.ops on temporary cubes only.
- Never load or save a scene.
"""

import sys
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scaffold_graph_debug  # noqa: E402


def _cube(mode, with_uv, seamed, *, orphan_pin=False):
    bpy.ops.mesh.primitive_cube_add(calc_uvs=False)
    obj = bpy.context.object
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        for edge in bm.edges:
            edge.seam = seamed
        keep = bm.loops.layers.bool.new("Keep")
        for i, loop in enumerate(loop for face in bm.faces for loop in face.loops):
            loop[keep] = i % 3 == 0
        if orphan_pin:
            # Deleting a UV in BMesh can leave the pin flags under the default name.
            orphan = bm.loops.layers.bool.new(".pn.Float2")
            for i, loop in enumerate(loop for face in bm.faces for loop in face.loops):
                loop[orphan] = i % 2 == 1
        if with_uv:
            spare = bm.loops.layers.uv.new("Spare")
            for i, loop in enumerate(loop for face in bm.faces for loop in face.loops):
                loop[spare].uv = (i + 65.25, -i - 42.125)
                loop[spare].pin_uv = i % 2 == 0
            layer = bm.loops.layers.uv.new("Artist")
            for i, loop in enumerate(loop for face in bm.faces for loop in face.loops):
                loop[layer].uv = (i + 10.25, -i - 1.125)
                loop[layer].pin_uv = not seamed
                loop[layer].select = i % 3 == 1
                loop[layer].select_edge = i % 2 == 1
        bm.to_mesh(obj.data)
    finally:
        bm.free()
    if with_uv:
        obj.data.uv_layers.active_index = 1
    if mode == "EDIT":
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
    else:
        obj.data.polygons[0].select = False  # Object Mode still solves all six faces.
        bpy.data.objects["Cube"].select_set(True)
    return obj


def _state(obj):
    """Read exact UVs and flags from the live data, including the edit mesh."""
    edit = obj.mode == "EDIT"
    bm = bmesh.from_edit_mesh(obj.data) if edit else bmesh.new()
    try:
        if not edit:
            bm.from_mesh(obj.data)
        layers = bm.loops.layers.uv
        return {
            "mode": obj.mode,
            "active": bpy.context.view_layer.objects.active.name,
            "objects": sorted(o.name for o in bpy.context.selected_objects),
            "selection": [[item.select for item in group] for group in (bm.verts, bm.edges, bm.faces)],
            "seams": [edge.seam for edge in bm.edges],
            "active_uv": layers.active.name if layers.active else None,
            "uv_order": layers.keys(),
            "loop_flags": {
                layer.name: [loop[layer] for face in bm.faces for loop in face.loops]
                for layer in bm.loops.layers.bool.values()
            },
            "uv": {
                layer.name: [(tuple(loop[layer].uv), loop[layer].pin_uv) for face in bm.faces for loop in face.loops]
                for layer in layers.values()
            },
        }
    finally:
        if not edit:
            bm.free()


def _remove_cube(obj):
    if obj.mode == "EDIT":
        bpy.ops.object.mode_set(mode="OBJECT")
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(mesh)


def _expect_error(op, message):
    try:
        status = op()
    except RuntimeError as exc:  # Blender raises for self.report({"ERROR"}, ...).
        assert message in str(exc), str(exc)
    else:
        raise AssertionError(f"Expected {message}, got {status}")


def _check(name, mode, with_uv, seamed):
    from scaffold_core.layer_5_runtime import uv_transfer

    obj = _cube(mode, with_uv, seamed)
    before = _state(obj)
    other = _state(bpy.data.objects["Cube"])
    if with_uv:
        assert before["active_uv"] == "Artist" and before["uv_order"] == ["Spare", "Artist"]
        assert len(before["uv"]["Artist"]) == 24
        assert all(pin == (not seamed) for _, pin in before["uv"]["Artist"])
    else:
        assert not before["uv"]
    op = getattr(bpy.ops.scaffold_graph_debug, name)
    assert op.poll(), name
    if seamed:
        bpy.ops.ed.undo_push(message="Before UV write")
        with (
            patch.object(uv_transfer, "write_quilt_uvs", wraps=uv_transfer.write_quilt_uvs) as quilts,
            patch.object(uv_transfer, "_unwrap_quilts", wraps=uv_transfer._unwrap_quilts) as unwrap,
        ):
            assert op("EXEC_DEFAULT", True) == {"FINISHED"}
            assert quilts.call_count == unwrap.call_count == int(name == "write_uv_quilts")
        after = _state(obj)
        assert _state(bpy.data.objects["Cube"]) == other
        loops = after["uv"][after["active_uv"]]
        assert len(loops) == 24 and all(pin for _, pin in loops)
        assert len({uv for uv, _ in loops}) >= 4
        assert all(before[k] == after[k] for k in ("mode", "active", "objects", "selection", "seams"))
        assert before["loop_flags"]["Keep"] == after["loop_flags"]["Keep"]
        if with_uv:
            assert after["active_uv"] == "Artist" and after["uv_order"] == before["uv_order"]
            assert after["uv"]["Spare"] == before["uv"]["Spare"]
        assert bpy.ops.ed.undo() == {"FINISHED"}
        obj = bpy.context.object  # Undo replaces the object in Object Mode.
        assert _state(obj) == before
    else:
        with (
            patch.object(uv_transfer, "write_pinned_uvs", wraps=uv_transfer.write_pinned_uvs) as pins,
            patch.object(uv_transfer, "write_quilt_uvs", wraps=uv_transfer.write_quilt_uvs) as quilts,
        ):
            _expect_error(op, "TOPOLOGY_PATCH_OUTER_LOOP_COUNT")
            pins.assert_not_called()
            quilts.assert_not_called()
        after = _state(obj)
        assert before == after, [k for k in before if before[k] != after[k]]
    assert _state(bpy.data.objects["Cube"]) == other
    _remove_cube(obj)


def _check_rollback(name, mode, with_uv, fault, *, stale=None):
    from scaffold_core.layer_5_runtime import uv_transfer

    orphan_pin = not with_uv and fault in ("flush", "rescale")
    obj = _cube(mode, with_uv, True, orphan_pin=orphan_pin)
    if mode == "EDIT":
        bpy.ops.mesh.select_mode(type="FACE")
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        bm.faces[0].select_set(False)  # Four loops outside the solve.
        bmesh.update_edit_mesh(obj.data)
    before = _state(obj)
    if orphan_pin:
        assert sum(before["loop_flags"][".pn.Float2"]) == 12
    other = _state(bpy.data.objects["Cube"])
    observed = []
    op = getattr(bpy.ops.scaffold_graph_debug, name)
    if stale:
        # Bypass the operator's mesh sync so the writer sees the dirty indices.
        from scaffold_core.layer_0_source.blender_io import read_source_mesh_from_blender
        from scaffold_core.layer_5_runtime.pins import run_skeleton_solve
        from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations

        source = read_source_mesh_from_blender(bpy.context)
        result = run_skeleton_solve(run_pass_1_relations(run_pass_0(source)))
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        if stale == "swapped":
            bm.faces[0].index, bm.faces[1].index = 1, 0
        else:
            for face in bm.faces:
                face.index = -1
        for vertex in bm.verts:
            vertex.index = -1

        def op():
            return uv_transfer.write_quilt_uvs(bpy.context, result)

    def fail(*args, **kwargs):
        state = _state(obj)
        loops = state["uv"][state["active_uv"]]
        if mode == "EDIT" and with_uv:
            assert loops[:4] == before["uv"]["Artist"][:4]
        if orphan_pin:
            assert state["loop_flags"][".pn.Float2"] == before["loop_flags"][".pn.Float2"]
        observed.append(sum(pin for _, pin in loops))
        if fault == "cancel":
            return {"CANCELLED"}
        raise RuntimeError(f"injected {fault}")

    if fault == "flush":
        flush = uv_transfer._flush_uvs

        def flush_once(*args):
            flush(*args)
            if not observed:  # Let the rollback flush succeed.
                fail()

        injection = patch.object(uv_transfer, "_flush_uvs", side_effect=flush_once)
    elif fault == "rescale":
        # The real Blender unwrap must finish before this hook is reached.
        injection = patch.object(uv_transfer, "_rescale_loose_charts", side_effect=fail)
    else:
        unwrap = uv_transfer._unwrap_quilts
        stub = SimpleNamespace(ops=SimpleNamespace(uv=SimpleNamespace(unwrap=fail)))
        injection = patch.object(uv_transfer, "_unwrap_quilts", side_effect=lambda _bpy, *a: unwrap(stub, *a))
    with injection:
        expected = "UV_UNWRAP_FAILED: {'CANCELLED'}" if fault == "cancel" else f"injected {fault}"
        _expect_error(op, expected)
    assert observed == [20 if mode == "EDIT" else 24], observed
    after = _state(obj)
    assert before == after, [k for k in before if before[k] != after[k]]
    assert _state(bpy.data.objects["Cube"]) == other
    _remove_cube(obj)


def _check_mode_change(direction, with_uv, fault):
    from scaffold_core.layer_5_runtime import uv_transfer

    obj = _cube("OBJECT", with_uv, True)
    before = _state(obj)
    other = _state(bpy.data.objects["Cube"])
    calls = []

    def mode_set(*, mode):
        calls.append(mode)
        if mode == direction and (fault == "persistent" or calls.count(mode) == 1):
            if fault == "late":
                bpy.ops.object.mode_set(mode=mode)
            if fault in ("raise", "late"):
                raise RuntimeError("injected mode change")
            return {"FINISHED"} if fault == "wrong_mode" else {"CANCELLED"}
        return bpy.ops.object.mode_set(mode=mode)

    stub = SimpleNamespace(ops=SimpleNamespace(object=SimpleNamespace(mode_set=mode_set)))
    change = uv_transfer._set_mode
    with patch.object(uv_transfer, "_set_mode", side_effect=lambda _bpy, o, m: change(stub, o, m)):
        code = "UV_MODE_RESTORE_FAILED" if fault == "persistent" else f"UV_MODE_CHANGE_FAILED: {direction}"
        _expect_error(bpy.ops.scaffold_graph_debug.write_uv_quilts, code)
    after = _state(obj)
    if fault == "persistent":
        assert calls.count("OBJECT") >= 2 and obj.mode == "EDIT"
        assert all(before[k] == after[k] for k in ("uv", "loop_flags", "seams", "objects", "active"))
    else:
        assert before == after, [k for k in before if before[k] != after[k]]
    assert _state(bpy.data.objects["Cube"]) == other
    _remove_cube(obj)


def main():
    assert bpy.app.background and not bpy.data.filepath and "--factory-startup" in sys.argv
    names = ("write_uv_g5a", "write_uv_quilts")
    for cycle in (1, 2):
        scaffold_graph_debug.register()
        try:
            for case in product(names, ("OBJECT", "EDIT"), (True, False), (True, False)):
                try:
                    _check(*case)
                except Exception as exc:
                    raise AssertionError(f"registration {cycle}, operator/mode/UV/seams {case}") from exc
            print(f"UV operators registration {cycle}: 8 writes with undo, 8 blocking refusals passed", flush=True)
            if cycle == 2:
                for name, mode, with_uv in product(names, ("OBJECT", "EDIT"), (True, False)):
                    faults = ("flush", "cancel", "unwrap", "rescale") if name == "write_uv_quilts" else ("flush",)
                    for fault in faults:
                        try:
                            _check_rollback(name, mode, with_uv, fault)
                        except Exception as exc:
                            raise AssertionError(f"rollback {name} {mode} UV={with_uv} {fault}") from exc
                print("UV operators: 20 rollback checks passed", flush=True)
                for stale in ("swapped", "missing"):
                    _check_rollback("write_uv_quilts", "EDIT", True, "cancel", stale=stale)
                for case in product(("EDIT", "OBJECT"), (True, False), ("cancel", "raise", "late", "wrong_mode")):
                    _check_mode_change(*case)
                _check_mode_change("OBJECT", True, "persistent")
                print("UV operators: 2 stale index and 17 mode change checks passed", flush=True)
        finally:
            scaffold_graph_debug.unregister()


if __name__ == "__main__":
    main()
