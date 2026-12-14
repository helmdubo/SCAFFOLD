"""
Layer: dev tooling

Rules:
- Run with blender -b --factory-startup --disable-autoexec --python-exit-code 5 --python quilt_layout.py.
- Exercise the optional UV layout on temporary cubes, without loading or saving a file.
"""

import sys
from dataclasses import replace
from itertools import product
from pathlib import Path

import bpy

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 3)]
from uv_operators import _cube, _remove_cube, _state  # noqa: E402
from scaffold_core.layer_0_source.blender_io import read_source_mesh_from_blender  # noqa: E402
from scaffold_core.layer_5_runtime.pins import run_skeleton_solve  # noqa: E402
from scaffold_core.layer_5_runtime.uv_transfer import staged_quilt_uvs, write_quilt_uvs  # noqa: E402
from scaffold_core.pipeline.passes import run_pass_0, run_pass_1_relations  # noqa: E402


def _exercise(mode, with_uv):
    obj = _cube(mode, with_uv, True)
    source = read_source_mesh_from_blender(bpy.context)
    # Leave the first face and its four loops outside the solve.
    selected = tuple(k for k in source.faces if k != "f0")
    result = run_skeleton_solve(run_pass_1_relations(run_pass_0(replace(source, selected_face_ids=selected))))
    before = _state(obj)
    other = _state(bpy.data.objects["Cube"])

    def move(points):
        assert sorted(points) == sorted(selected)
        assert all(type(row) is tuple and len(row) == 4 for row in points.values())
        assert all(type(uv) is tuple and len(uv) == 2 for row in points.values() for uv in row)
        assert _state(obj)["seams"] == before["seams"]
        return {key: tuple((-v, u) for u, v in row) for key, row in points.items()}, {"moved": 5}

    def fail(points):
        raise RuntimeError("injected layout failure")

    def corrupt(points, bad):
        points, summary = move(points)
        points["f5"] = bad
        return points, summary

    for operation in (
        fail, lambda uv: (uv, None), lambda uv: ({"f0": uv["f1"], **uv}, {}),
        lambda uv: ({k: v for k, v in uv.items() if k != "f1"}, {}),
        lambda uv: corrupt(uv, ()), lambda uv: corrupt(uv, ((0.0,),) * 4),
        lambda uv: corrupt(uv, ((float("nan"), 0.0),) * 4),
        lambda uv: corrupt(uv, ((0.0, float("inf")),) * 4),
        lambda uv: corrupt(uv, ((1e100, 0.0),) * 4), move,
    ):
        try:
            with staged_quilt_uvs(bpy.context, result, layout=operation, preserve_flags=True) as summary:
                assert operation is move and summary["layout"] == {"moved": 5}
                raise RuntimeError("injected publication failure")
        except (ValueError, RuntimeError) as exc:
            assert str(exc).startswith(("UV_LAYOUT_INVALID", "injected")), str(exc)
        assert _state(obj) == before

    with staged_quilt_uvs(bpy.context, result, layout=move, preserve_flags=True):
        transformed = _state(obj)
        if with_uv:
            assert transformed["loop_flags"] == before["loop_flags"]
            assert transformed["uv"]["Spare"] == before["uv"]["Spare"]
            assert transformed["uv"]["Artist"][:4] == before["uv"]["Artist"][:4]
    assert "layout" not in write_quilt_uvs(bpy.context, result)
    plain = _state(obj)
    assert write_quilt_uvs(bpy.context, result, layout=move)["layout"] == {"moved": 5}
    after = _state(obj)
    key = after["active_uv"]
    expected = [(u, v) for (u, v), _ in plain["uv"][key]]
    expected[4:] = [(-v, u) for u, v in expected[4:]]
    assert [uv for uv, _ in after["uv"][key]] == expected == [uv for uv, _ in transformed["uv"][key]]
    assert after["loop_flags"] == plain["loop_flags"]
    assert all(before[k] == after[k] for k in ("mode", "active", "objects", "seams", "selection"))
    assert _state(bpy.data.objects["Cube"]) == other
    _remove_cube(obj)


if __name__ == "__main__":
    assert bpy.app.background and "--factory-startup" in sys.argv and not bpy.data.filepath
    for case in product(("EDIT", "OBJECT"), (True, False)):
        _exercise(*case)
        print("QUILT_LAYOUT_OK", case)
