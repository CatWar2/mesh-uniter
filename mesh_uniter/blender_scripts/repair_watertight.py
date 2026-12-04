"""Blender background worker script for inspecting and repairing meshes to watertight."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import bmesh
import bpy


def _mesh_stats(bm: bmesh.types.BMesh) -> dict[str, int]:
    """Compute manifold/watertight topology counts on a BMesh."""
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return {
        "verts": len(bm.verts),
        "edges": len(bm.edges),
        "faces": len(bm.faces),
        "boundary_e": sum(1 for e in bm.edges if len(e.link_faces) == 1),
        "nonman_e": sum(1 for e in bm.edges if len(e.link_faces) > 2),
        "wire_e": sum(1 for e in bm.edges if len(e.link_faces) == 0),
        "nonman_v": sum(1 for v in bm.verts if not v.is_manifold),
        "loose_v": sum(1 for v in bm.verts if len(v.link_faces) == 0),
        "non_contig": sum(1 for e in bm.edges if len(e.link_faces) == 2 and not e.is_contiguous),
    }


def _count_islands(bm: bmesh.types.BMesh) -> list[list[bmesh.types.BMVert]]:
    """Return connected vertex components sorted largest-first."""
    visited: set[bmesh.types.BMVert] = set()
    islands: list[list[bmesh.types.BMVert]] = []
    for v in bm.verts:
        if v in visited:
            continue
        stack = [v]
        comp: list[bmesh.types.BMVert] = []
        visited.add(v)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.link_edges:
                other = e.other_vert(cur)
                if other not in visited:
                    visited.add(other)
                    stack.append(other)
        islands.append(comp)
    islands.sort(key=len, reverse=True)
    return islands


def _import_mesh(filepath: str) -> bpy.types.Object:
    """Import an OBJ or STL into a clean Blender scene and join into a single mesh object."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    ext = Path(filepath).suffix.lower()
    if ext == ".obj":
        bpy.ops.wm.obj_import(filepath=filepath)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=filepath)
    else:
        raise ValueError(f"Unsupported mesh extension: {ext}")

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh geometry found in {filepath}")

    if len(meshes) == 1:
        obj = meshes[0]
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        return obj

    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.join()
    return bpy.context.view_layer.objects.active


def _is_strictly_watertight(stats: dict[str, int], volume: float) -> bool:
    return (
        stats["verts"] > 0
        and stats["faces"] > 0
        and stats["boundary_e"] == 0
        and stats["nonman_e"] == 0
        and stats["wire_e"] == 0
        and stats["nonman_v"] == 0
        and stats["loose_v"] == 0
        and stats["non_contig"] == 0
        and volume > 0
    )


def _surgical_repair(
    bm: bmesh.types.BMesh,
    merge_dist: float,
    max_rounds: int,
    drop_small_islands: bool,
    small_island_ratio: float,
) -> dict[str, object]:
    """Run iterative surgical watertight cleanup in BMesh."""
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_dist)
    merged_stats = _mesh_stats(bm)
    print(
        f"[Merged {merge_dist:g}] v={merged_stats['verts']:,} f={merged_stats['faces']:,} "
        f"be={merged_stats['boundary_e']} nme={merged_stats['nonman_e']} nmv={merged_stats['nonman_v']}",
        flush=True,
    )

    rounds_done = 0
    for rnd in range(1, max_rounds + 1):
        rounds_done = rnd

        # 1. Remove thin fin faces (>= 2 boundary edges on the same face)
        fins = [f for f in bm.faces if sum(1 for e in f.edges if len(e.link_faces) == 1) >= 2]
        if fins:
            bmesh.ops.delete(bm, geom=fins, context="FACES")

        # 2. Remove faces touching non-manifold edges (> 2 linked faces)
        nme = [e for e in bm.edges if len(e.link_faces) > 2]
        if nme:
            bad_faces = list({f for e in nme for f in e.link_faces})
            bmesh.ops.delete(bm, geom=bad_faces, context="FACES")

        # 3. Remove faces touching bowtie / pinch non-manifold vertices
        bowtie_verts = []
        for v in bm.verts:
            if not v.link_faces:
                continue
            b_edges = [e for e in v.link_edges if len(e.link_faces) == 1]
            if len(b_edges) > 2 or (len(b_edges) == 0 and not v.is_manifold):
                bowtie_verts.append(v)
        if bowtie_verts:
            bad_faces = list({f for v in bowtie_verts for f in v.link_faces})
            bmesh.ops.delete(bm, geom=bad_faces, context="FACES")

        # 4. Clean loose edges & loose vertices
        le = [e for e in bm.edges if len(e.link_faces) == 0]
        if le:
            bmesh.ops.delete(bm, geom=le, context="EDGES")
        lv = [v for v in bm.verts if len(v.link_faces) == 0]
        if lv:
            bmesh.ops.delete(bm, geom=lv, context="VERTS")

        # 5. Fill boundary loops using holes_fill + triangle_fill fallback
        be = [e for e in bm.edges if len(e.link_faces) == 1]
        if be:
            res = bmesh.ops.holes_fill(bm, edges=be, sides=0)
            if res["faces"]:
                bmesh.ops.triangulate(bm, faces=res["faces"])

        be_rem = [e for e in bm.edges if len(e.link_faces) == 1]
        if be_rem:
            bmesh.ops.triangle_fill(bm, edges=be_rem, use_beauty=True, use_dissolve=False)

        st = _mesh_stats(bm)
        print(
            f"[Round {rnd}] v={st['verts']:,} e={st['edges']:,} f={st['faces']:,} | "
            f"boundary_e={st['boundary_e']} nonman_e={st['nonman_e']} wire_e={st['wire_e']} "
            f"nonman_v={st['nonman_v']} loose_v={st['loose_v']}",
            flush=True,
        )
        if (
            st["boundary_e"] == 0
            and st["nonman_e"] == 0
            and st["wire_e"] == 0
            and st["nonman_v"] == 0
            and st["loose_v"] == 0
        ):
            break

    islands = _count_islands(bm)
    island_sizes = [len(c) for c in islands]
    dropped_islands = 0
    if drop_small_islands and len(islands) > 1:
        main_sz = len(islands[0])
        drop_verts = [v for comp in islands[1:] if len(comp) < main_sz * small_island_ratio for v in comp]
        if drop_verts:
            dropped_islands = sum(1 for comp in islands[1:] if len(comp) < main_sz * small_island_ratio)
            bmesh.ops.delete(bm, geom=drop_verts, context="VERTS")
            islands = _count_islands(bm)
            island_sizes = [len(c) for c in islands]

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    vol = float(bm.calc_volume())
    final_stats = _mesh_stats(bm)
    chi = final_stats["verts"] - final_stats["edges"] + final_stats["faces"]

    return {
        "merged_stats": merged_stats,
        "rounds": rounds_done,
        "island_sizes": island_sizes[:10],
        "island_count": len(island_sizes),
        "dropped_islands": dropped_islands,
        "euler_chi": chi,
        "volume": vol,
        "repaired_stats": final_stats,
    }


def _verify_file(filepath: str) -> dict[str, object]:
    """Re-import exported file in a fresh Blender scene to verify watertightness."""
    obj = _import_mesh(filepath)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    st = _mesh_stats(bm)
    vol = float(bm.calc_volume())
    degen = sum(1 for f in bm.faces if f.calc_area() < 1e-12)
    islands = _count_islands(bm)
    bm.free()
    strict = _is_strictly_watertight(st, vol)
    return {
        **st,
        "degen_faces": degen,
        "island_count": len(islands),
        "volume": vol,
        "strictly_watertight": strict,
    }


def main() -> int:
    if "--" not in sys.argv:
        raise RuntimeError("Expected '-- <config.json>' arguments")
    cfg_path = Path(sys.argv[sys.argv.index("--") + 1])
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    mode = cfg.get("mode", "repair")
    in_path = cfg["input_path"]
    merge_dist = float(cfg.get("merge_dist", 1e-5))

    obj = _import_mesh(in_path)
    dims = [round(float(x), 4) for x in obj.dimensions]

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    raw_stats = _mesh_stats(bm)
    raw_vol = float(bm.calc_volume())
    raw_islands = len(_count_islands(bm))

    result: dict[str, object] = {
        "blender_version": bpy.app.version_string,
        "input_path": in_path,
        "dimensions": dims,
        "raw": {
            **raw_stats,
            "island_count": raw_islands,
            "volume": raw_vol,
            "strictly_watertight": _is_strictly_watertight(raw_stats, raw_vol),
        },
    }

    if mode == "inspect":
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_dist)
        merged_st = _mesh_stats(bm)
        merged_vol = float(bm.calc_volume())
        merged_islands = len(_count_islands(bm))
        bm.free()
        result["merged"] = {
            **merged_st,
            "island_count": merged_islands,
            "volume": merged_vol,
            "strictly_watertight": _is_strictly_watertight(merged_st, merged_vol),
        }
        print("__RESULT_JSON__:" + json.dumps(result), flush=True)
        return 0

    repair_info = _surgical_repair(
        bm,
        merge_dist=merge_dist,
        max_rounds=int(cfg.get("max_rounds", 15)),
        drop_small_islands=bool(cfg.get("drop_small_islands", True)),
        small_island_ratio=float(cfg.get("small_island_ratio", 0.01)),
    )
    result.update(repair_info)

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()

    # Optional Voxel Remesh fallback if surgical repair still left defects
    repaired_st = repair_info["repaired_stats"]
    if cfg.get("voxel_remesh_fallback") and not _is_strictly_watertight(repaired_st, repair_info["volume"]):
        voxel_size = float(cfg.get("voxel_size", 0.005))
        print(f"[Fallback] Running Blender Voxel Remesh (voxel_size={voxel_size})...", flush=True)
        mod = obj.modifiers.new(name="VoxelRemesh", type="REMESH")
        mod.mode = "VOXEL"
        mod.voxel_size = voxel_size
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.modifier_apply(modifier=mod.name)

        bm_fb = bmesh.new()
        bm_fb.from_mesh(obj.data)
        bmesh.ops.recalc_face_normals(bm_fb, faces=bm_fb.faces[:])
        bm_fb.to_mesh(obj.data)
        result["voxel_fallback_used"] = True
        result["repaired_stats"] = _mesh_stats(bm_fb)
        result["volume"] = float(bm_fb.calc_volume())
        bm_fb.free()
        obj.data.update()

    out_obj = cfg["output_obj"]
    tmp_obj = str(Path(out_obj).with_name(Path(out_obj).name + ".tmp.obj"))
    bpy.ops.wm.obj_export(
        filepath=tmp_obj,
        export_selected_objects=False,
        export_materials=False,
        export_uv=bool(cfg.get("export_uv", False)),
        export_normals=bool(cfg.get("export_normals", True)),
        export_triangulated_mesh=True,
    )
    os.replace(tmp_obj, out_obj)
    obj_size = os.path.getsize(out_obj)
    result["output_obj"] = out_obj
    result["output_obj_bytes"] = obj_size

    out_stl = cfg.get("output_stl")
    if out_stl:
        tmp_stl = str(Path(out_stl).with_name(Path(out_stl).name + ".tmp.stl"))
        bpy.ops.wm.stl_export(filepath=tmp_stl, export_selected_objects=False)
        os.replace(tmp_stl, out_stl)
        result["output_stl"] = out_stl
        result["output_stl_bytes"] = os.path.getsize(out_stl)

    verify_stats = _verify_file(out_obj)
    result["verified"] = verify_stats
    print(
        f"RE-IMPORT VERIFY: v={verify_stats['verts']:,} e={verify_stats['edges']:,} "
        f"f={verify_stats['faces']:,} | be={verify_stats['boundary_e']} "
        f"nme={verify_stats['nonman_e']} nmv={verify_stats['nonman_v']} "
        f"non_contig={verify_stats['non_contig']} vol={verify_stats['volume']:.6f} | "
        f"STRICTLY_WATERTIGHT={verify_stats['strictly_watertight']}",
        flush=True,
    )
    print("__RESULT_JSON__:" + json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
