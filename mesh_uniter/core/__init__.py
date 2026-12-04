"""Core mesh processing modules (no GUI dependencies)."""

from .cleanup import CleanupResult, find_cleanup_targets, preview_cleanup, run_cleanup
from .obj_ops import CompressResult, MergeOptions, MergeResult, compress_obj_file, merge_obj_parts
from .pipeline import ModelRunOutcome, PipelineConfig, format_bytes, process_model_folder
from .scanner import ModelFolder, natural_sort_key, scan_models
from .watertight import WatertightOptions, WatertightResult, find_blender_executable, run_blender_watertight

__all__ = [
    "CleanupResult",
    "CompressResult",
    "MergeOptions",
    "MergeResult",
    "ModelFolder",
    "ModelRunOutcome",
    "PipelineConfig",
    "WatertightOptions",
    "WatertightResult",
    "compress_obj_file",
    "find_blender_executable",
    "find_cleanup_targets",
    "format_bytes",
    "merge_obj_parts",
    "natural_sort_key",
    "preview_cleanup",
    "process_model_folder",
    "run_blender_watertight",
    "run_cleanup",
    "scan_models",
]
