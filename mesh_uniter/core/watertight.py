"""Subprocess wrapper around Blender headless mesh inspection and watertight repair."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

BLENDER_SCRIPT = Path(__file__).resolve().parent.parent / "blender_scripts" / "repair_watertight.py"


def find_blender_executable(preferred: str | None = None) -> Path | None:
    """Locate the Blender binary on the system."""
    if preferred:
        p = Path(preferred).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return p
    which = shutil.which("blender")
    if which:
        return Path(which)
    for candidate in ("/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender"):
        p = Path(candidate)
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


@dataclass
class WatertightOptions:
    """Configuration for Blender watertight inspection / repair."""

    merge_dist: float = 1e-5
    max_rounds: int = 15
    drop_small_islands: bool = True
    small_island_ratio: float = 0.01
    export_uv: bool = False
    export_normals: bool = True
    export_stl: bool = False
    voxel_remesh_fallback: bool = False
    voxel_size: float = 0.005
    blender_path: str | None = None
    output_filename: str = "combined_watertight.obj"


@dataclass
class WatertightResult:
    """Parsed results from Blender inspection or repair."""

    input_path: Path
    output_obj: Path | None
    output_stl: Path | None
    strictly_watertight: bool
    raw_stats: dict[str, object] = field(default_factory=dict)
    verified_stats: dict[str, object] = field(default_factory=dict)
    dimensions: list[float] = field(default_factory=list)
    output_obj_bytes: int = 0
    output_stl_bytes: int = 0
    rounds: int = 0
    dropped_islands: int = 0
    euler_chi: int | None = None
    blender_version: str = ""
    raw_payload: dict[str, object] = field(default_factory=dict)


def run_blender_watertight(
    input_path: Path,
    mode: str = "repair",
    options: WatertightOptions | None = None,
    output_obj: Path | None = None,
    output_stl: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> WatertightResult:
    """Run Blender headless to inspect or repair a mesh to strictly watertight."""
    opts = options or WatertightOptions()
    blender = find_blender_executable(opts.blender_path)
    if blender is None:
        raise FileNotFoundError(
            "Blender executable not found. Please install Blender or specify its path in settings."
        )
    if not BLENDER_SCRIPT.is_file():
        raise FileNotFoundError(f"Missing Blender worker script: {BLENDER_SCRIPT}")

    in_file = Path(input_path).resolve()
    out_obj_path = (
        Path(output_obj).resolve()
        if output_obj
        else in_file.with_name(opts.output_filename)
    )
    out_stl_path: Path | None = None
    if mode == "repair" and (opts.export_stl or output_stl is not None):
        out_stl_path = (
            Path(output_stl).resolve()
            if output_stl
            else out_obj_path.with_suffix(".stl")
        )

    cfg: dict[str, object] = {
        "mode": mode,
        "input_path": str(in_file),
        "merge_dist": opts.merge_dist,
        "max_rounds": opts.max_rounds,
        "drop_small_islands": opts.drop_small_islands,
        "small_island_ratio": opts.small_island_ratio,
        "export_uv": opts.export_uv,
        "export_normals": opts.export_normals,
        "voxel_remesh_fallback": opts.voxel_remesh_fallback,
        "voxel_size": opts.voxel_size,
    }
    if mode == "repair":
        cfg["output_obj"] = str(out_obj_path)
        if out_stl_path is not None:
            cfg["output_stl"] = str(out_stl_path)

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", prefix="mesh_uniter_", delete=False, encoding="utf-8"
    ) as tf:
        json.dump(cfg, tf)
        cfg_file = Path(tf.name)

    payload: dict[str, object] | None = None
    log_lines: list[str] = []

    try:
        cmd = [
            str(blender),
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            str(BLENDER_SCRIPT),
            "--",
            str(cfg_file),
        ]
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as proc:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_check and cancel_check():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise InterruptedError("Blender operation cancelled by user.")

                line = raw_line.rstrip("\r\n")
                if line.startswith("__RESULT_JSON__:"):
                    payload = json.loads(line[len("__RESULT_JSON__:") :])
                    continue
                if line:
                    log_lines.append(line)
                    if progress_cb and not line.startswith("Blender quit"):
                        progress_cb(f"  [Blender] {line}")

            rc = proc.wait()
        if rc != 0:
            tail = "\n".join(log_lines[-15:])
            raise RuntimeError(f"Blender exited with code {rc}.\n{tail}")
        if payload is None:
            tail = "\n".join(log_lines[-15:])
            raise RuntimeError(f"Blender finished without returning stats JSON.\n{tail}")
    finally:
        cfg_file.unlink(missing_ok=True)

    verified = payload.get("verified") or payload.get("merged") or payload.get("raw") or {}
    strict = bool(verified.get("strictly_watertight", False))

    return WatertightResult(
        input_path=in_file,
        output_obj=Path(payload["output_obj"]) if payload.get("output_obj") else None,
        output_stl=Path(payload["output_stl"]) if payload.get("output_stl") else None,
        strictly_watertight=strict,
        raw_stats=dict(payload.get("raw") or {}),
        verified_stats=dict(verified),
        dimensions=list(payload.get("dimensions") or []),
        output_obj_bytes=int(payload.get("output_obj_bytes") or 0),
        output_stl_bytes=int(payload.get("output_stl_bytes") or 0),
        rounds=int(payload.get("rounds") or 0),
        dropped_islands=int(payload.get("dropped_islands") or 0),
        euler_chi=int(payload["euler_chi"]) if "euler_chi" in payload else None,
        blender_version=str(payload.get("blender_version") or ""),
        raw_payload=payload,
    )
