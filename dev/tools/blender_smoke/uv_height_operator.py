"""
Layer: dev tooling

Rules:
- Run with blender -b --factory-startup --disable-autoexec --python-exit-code 5 --python uv_height_operator.py.
- Verify the registered quilt operator on two disconnected storeys. Never open or save a scene.
"""

import sys
from math import radians
from pathlib import Path
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scaffold_graph_debug  # noqa: E402


def _two_storeys():
    mesh = bpy.data.meshes.new("Two storeys")
    vertices = [
        (x, 0, z) for base in (0, 3)
        for x, z in ((0, base), (2, base), (2, base + 3), (0, base + 3))
    ]
    mesh.from_pydata(vertices, [], [(0, 1, 2, 3), (4, 5, 6, 7)])
    mesh.update()
    obj = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    obj.location = (23, -18, 7)
    return obj


def main():
    assert bpy.app.background and not bpy.data.filepath and "--factory-startup" in sys.argv
    scaffold_graph_debug.register()
    try:
        from scaffold_core.pipeline import height_layout

        obj = _two_storeys()
        settings = bpy.context.scene.scaffold_graph_debug_settings
        assert settings.uv_height_mode == "OFF" and settings.uv_height_scale == 0.25
        settings.split_vertical_from_horizontal = False
        ops = bpy.ops.scaffold_graph_debug
        with patch.object(height_layout, "make_height_layout", side_effect=AssertionError("unexpected layout")):
            assert ops.write_uv_quilts() == {"FINISHED"}
            settings.uv_height_mode = "WORLD"
            assert ops.write_uv_g5a() == {"FINISHED"}

        for mode, angle, axis, scale in (("WORLD", -90, "+Y", 0.5), ("NEAREST", 30, "+Z", 0.25)):
            obj.rotation_euler.x = radians(angle)
            bpy.context.view_layer.update()
            settings.world_up_axis = axis
            settings.uv_height_mode = mode
            settings.uv_height_scale = scale
            assert ops.write_uv_quilts() == {"FINISHED"}
            uv = obj.data.uv_layers.active.data
            actual = [loop.uv.y for loop in uv]
            expected = [z * scale for z in (0, 0, 3, 3, 3, 3, 6, 6)]
            assert len(actual) == 8 and max(abs(a - b) for a, b in zip(actual, expected)) < 1e-5, (mode, actual)
            assert not any(e.use_seam for e in obj.data.edges)

        def refuse(_uv):
            raise ValueError("HEIGHT_TEST_REFUSAL")

        before = [tuple(item.uv) for item in obj.data.uv_layers.active.data]
        with patch.object(height_layout, "make_height_layout", return_value=refuse):
            try:
                ops.write_uv_quilts()
            except RuntimeError as error:
                assert "HEIGHT_TEST_REFUSAL" in str(error), error
            else:
                raise AssertionError("The operator must report a refused height layout")
        assert [tuple(item.uv) for item in obj.data.uv_layers.active.data] == before
        print("HEIGHT_UI_OK", flush=True)
    finally:
        scaffold_graph_debug.unregister()


if __name__ == "__main__":
    main()
