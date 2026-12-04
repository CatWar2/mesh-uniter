#!/usr/bin/env python3
"""Entry point for Mesh Uniter (PySide6 desktop GUI and CLI)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mesh_uniter.core.cleanup import preview_cleanup, run_cleanup
from mesh_uniter.core.obj_ops import MergeOptions
from mesh_uniter.core.pipeline import PipelineConfig, format_bytes, process_model_folder
from mesh_uniter.core.scanner import scan_models
from mesh_uniter.core.watertight import WatertightOptions, run_blender_watertight


def _run_cli(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser()
    folders = scan_models(
        root,
        recursive=not args.no_recursive,
        deduplicate=not args.no_dedup,
    )
    if not folders:
        print(f"No OBJ model folders found under: {root}")
        return 1

    print(f"Discovered {len(folders)} model folder(s) under {root}:")
    for mf in folders:
        if mf.parts_total > 0:
            desc = f"{mf.parts_unique}/{mf.parts_total} unique/total parts ({format_bytes(mf.total_input_bytes)})"
        elif mf.combined_path:
            desc = f"combined.obj ({format_bytes(mf.combined_bytes)})"
        else:
            desc = f"watertight ({format_bytes(mf.watertight_bytes)})"
        print(f"  - {mf.rel_name}: {desc}, pngs={len(mf.png_files)}")

    wt_opts = WatertightOptions(
        merge_dist=args.merge_dist,
        export_uv=args.keep_uv,
        export_stl=args.stl,
        voxel_remesh_fallback=args.voxel_fallback,
        voxel_size=args.voxel_size,
        blender_path=args.blender,
    )

    if args.inspect:
        for mf in folders:
            src = mf.watertight_path or mf.primary_watertight_source
            if src is None:
                print(f"[{mf.rel_name}] Skipping inspect (no combined.obj or single source OBJ)")
                continue
            res = run_blender_watertight(src, mode="inspect", options=wt_opts, progress_cb=print)
            st = res.verified_stats
            print(
                f"[{mf.rel_name}] STRICTLY_WATERTIGHT={res.strictly_watertight} | "
                f"v={st.get('verts', 0):,} f={st.get('faces', 0):,} "
                f"be={st.get('boundary_e', '?')} nme={st.get('nonman_e', '?')} "
                f"vol={st.get('volume', 0.0):.6f}"
            )
        return 0

    cfg = PipelineConfig(
        do_combine=not args.no_combine,
        deduplicate=not args.no_dedup,
        compress_existing_combined=True,
        merge_options=MergeOptions(
            trim_precision=not args.no_trim,
            v_decimals=args.v_dec,
            vt_decimals=args.vt_dec,
            vn_decimals=args.vn_dec,
            create_mtl=not args.no_mtl,
            target_max_mb=args.max_mb,
            allow_strip_normals_for_target=args.strip_vn_if_needed,
        ),
        do_watertight=args.watertight,
        watertight_options=wt_opts,
    )

    had_error = False
    for mf in folders:
        outcome = process_model_folder(mf, cfg, progress_cb=print)
        if outcome.error:
            had_error = True

    if args.cleanup:
        plan = preview_cleanup(folders, require_combined=True)
        if plan.planned_files == 0:
            print("Cleanup: no eligible model_*.obj files to remove.")
        else:
            proceed = args.yes
            if not proceed:
                ans = input(
                    f"Delete {plan.planned_files} model_*.obj files ({format_bytes(plan.planned_bytes)})? [y/N]: "
                )
                proceed = ans.strip().lower() in {"y", "yes"}
            if proceed:
                res = run_cleanup(folders, require_combined=True, progress_cb=print)
                print(
                    f"Cleanup finished: removed {res.deleted_files} files ({format_bytes(res.freed_bytes)} freed)."
                )
            else:
                print("Cleanup skipped.")

    return 1 if had_error else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mesh-uniter",
        description="Deduplicate, combine, precision-compress, watertight-repair, and clean up split OBJ models.",
    )
    parser.add_argument("path", nargs="?", help="Optional model folder or batch root folder")
    parser.add_argument("--cli", action="store_true", help="Run in headless CLI mode instead of GUI")
    parser.add_argument("--no-recursive", action="store_true", help="Only scan top-level folder")
    parser.add_argument("--no-dedup", action="store_true", help="Do not deduplicate identical chunks")
    parser.add_argument("--no-combine", action="store_true", help="Skip combine/compress step")
    parser.add_argument("--no-trim", action="store_true", help="Keep original full float precision")
    parser.add_argument("--no-mtl", action="store_true", help="Do not generate combined.mtl")
    parser.add_argument("--v-dec", type=int, default=6, help="Vertex decimal precision (default: 6)")
    parser.add_argument("--vt-dec", type=int, default=6, help="UV decimal precision (default: 6)")
    parser.add_argument("--vn-dec", type=int, default=4, help="Normal decimal precision (default: 4)")
    parser.add_argument("--max-mb", type=float, default=None, help="Optional target size cap in MiB")
    parser.add_argument(
        "--strip-vn-if-needed",
        action="store_true",
        help="Strip vertex normals if precision trimming still exceeds --max-mb",
    )
    parser.add_argument("--watertight", action="store_true", help="Repair mesh to watertight using Blender")
    parser.add_argument("--inspect", action="store_true", help="Inspect watertightness only (no writes)")
    parser.add_argument("--stl", action="store_true", help="Also export .stl alongside combined_watertight.obj")
    parser.add_argument("--keep-uv", action="store_true", help="Preserve UVs on watertight export")
    parser.add_argument("--merge-dist", type=float, default=1e-5, help="Blender merge-by-distance threshold")
    parser.add_argument("--voxel-fallback", action="store_true", help="Run voxel remesh if holes remain")
    parser.add_argument("--voxel-size", type=float, default=0.005, help="Voxel size for remesh fallback")
    parser.add_argument("--blender", type=str, default=None, help="Path to blender executable")
    parser.add_argument("--cleanup", action="store_true", help="Delete verified model_*.obj files afterwards")
    parser.add_argument("--yes", action="store_true", help="Confirm CLI cleanup without interactive prompt")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cli:
        if not args.path:
            parser.error("--cli requires a folder path.")
        return _run_cli(args)

    from mesh_uniter.gui.main_window import launch_gui

    init_path = Path(args.path).expanduser() if args.path else None
    return launch_gui(initial_path=init_path)


if __name__ == "__main__":
    raise SystemExit(main())
