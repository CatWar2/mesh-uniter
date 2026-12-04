"""Unified per-model execution pipeline shared by GUI and CLI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .obj_ops import (
    CompressResult,
    MergeOptions,
    MergeResult,
    compress_obj_file,
    merge_obj_parts,
)
from .scanner import ModelFolder
from .watertight import WatertightOptions, WatertightResult, run_blender_watertight


@dataclass
class PipelineConfig:
    """Configuration for processing one or more ModelFolder items."""

    do_combine: bool = True
    deduplicate: bool = True
    compress_existing_combined: bool = True
    merge_options: MergeOptions = field(default_factory=MergeOptions)
    do_watertight: bool = False
    watertight_options: WatertightOptions = field(default_factory=WatertightOptions)


@dataclass
class ModelRunOutcome:
    """Outcome of processing a single ModelFolder."""

    folder: ModelFolder
    merge_result: MergeResult | None = None
    compress_result: CompressResult | None = None
    watertight_result: WatertightResult | None = None
    error: str | None = None


def format_bytes(num_bytes: int) -> str:
    """Human-readable MiB/GiB byte formatting."""
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GiB"
    return f"{num_bytes / (1024 ** 2):.2f} MiB"


def process_model_folder(
    mf: ModelFolder,
    config: PipelineConfig,
    progress_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ModelRunOutcome:
    """Execute combine, optional compression, and optional watertight repair on one folder."""
    outcome = ModelRunOutcome(folder=mf)

    try:
        if config.do_combine:
            if mf.part_files:
                parts = mf.unique_files if config.deduplicate else mf.part_files
                out_obj = mf.folder_path / config.merge_options.output_filename
                if progress_cb:
                    progress_cb(
                        f"[{mf.rel_name}] Combining {len(parts)}/{mf.parts_total} part(s) -> {out_obj.name}"
                    )
                res = merge_obj_parts(
                    parts=parts,
                    out_obj=out_obj,
                    options=config.merge_options,
                    png_files=mf.png_files,
                    object_name=mf.folder_path.name,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                )
                outcome.merge_result = res
                mf.combined_path = res.output_path
                mf.combined_bytes = res.output_bytes
                if progress_cb:
                    progress_cb(
                        f"  -> {res.output_path.name}: {format_bytes(res.output_bytes)} | "
                        f"v={res.v_count:,} f={res.f_count:,} bad_idx={res.bad_indices} ({res.compression_note})"
                    )
            elif (
                config.compress_existing_combined
                and config.merge_options.trim_precision
                and mf.combined_path
                and mf.combined_path.is_file()
            ):
                if progress_cb:
                    progress_cb(f"[{mf.rel_name}] Compressing existing {mf.combined_path.name}...")
                comp = compress_obj_file(
                    mf.combined_path,
                    v_decimals=config.merge_options.v_decimals,
                    vt_decimals=config.merge_options.vt_decimals,
                    vn_decimals=config.merge_options.vn_decimals,
                    target_max_mb=config.merge_options.target_max_mb,
                    allow_strip_normals=config.merge_options.allow_strip_normals_for_target,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                )
                outcome.compress_result = comp
                mf.combined_bytes = comp.after_bytes
                if progress_cb:
                    progress_cb(
                        f"  -> Compressed {comp.output_path.name}: "
                        f"{format_bytes(comp.before_bytes)} -> {format_bytes(comp.after_bytes)} "
                        f"({comp.compression_note})"
                    )

        if config.do_watertight:
            src = mf.primary_watertight_source
            if src is None:
                raise FileNotFoundError(
                    f"No combined.obj or single source OBJ found in {mf.folder_path} for watertight repair."
                )
            if progress_cb:
                progress_cb(f"[{mf.rel_name}] Running Blender watertight repair on {src.name}...")
            wt = run_blender_watertight(
                input_path=src,
                mode="repair",
                options=config.watertight_options,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
            outcome.watertight_result = wt
            if wt.output_obj:
                mf.watertight_path = wt.output_obj
                mf.watertight_bytes = wt.output_obj_bytes
            if progress_cb:
                st = wt.verified_stats
                status = "STRICTLY WATERTIGHT" if wt.strictly_watertight else "NOT WATERTIGHT"
                stl_msg = (
                    f" + {wt.output_stl.name} ({format_bytes(wt.output_stl_bytes)})"
                    if wt.output_stl
                    else ""
                )
                progress_cb(
                    f"  -> {status} | {wt.output_obj.name if wt.output_obj else ''}"
                    f" ({format_bytes(wt.output_obj_bytes)}){stl_msg} | "
                    f"v={st.get('verts', 0):,} f={st.get('faces', 0):,} "
                    f"be={st.get('boundary_e', '?')} nme={st.get('nonman_e', '?')} "
                    f"vol={st.get('volume', 0.0):.5f}"
                )
    except Exception as exc:
        outcome.error = str(exc)
        if progress_cb:
            progress_cb(f"[{mf.rel_name}] ERROR: {exc}")

    return outcome
