"""Merge, deduplicate-aware combine, and precision-compress Wavefront OBJ files."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class MergeOptions:
    """Options controlling OBJ merging and float precision compression."""

    trim_precision: bool = True
    v_decimals: int = 6
    vt_decimals: int = 6
    vn_decimals: int = 4
    create_mtl: bool = True
    target_max_mb: float | None = None
    allow_strip_normals_for_target: bool = False
    output_filename: str = "combined.obj"


@dataclass
class MergeResult:
    """Summary of an OBJ merge operation."""

    output_path: Path
    mtl_path: Path | None
    parts_used: int
    v_count: int
    vt_count: int
    vn_count: int
    f_count: int
    bad_indices: int
    output_bytes: int
    compression_note: str = ""
    hit_target: bool = True


@dataclass
class CompressResult:
    """Summary of compressing an existing OBJ file."""

    output_path: Path
    before_bytes: int
    after_bytes: int
    v_count: int
    vt_count: int
    vn_count: int
    f_count: int
    compression_note: str
    hit_target: bool = True


def sanitize_obj_name(name: str) -> str:
    """Convert an arbitrary folder name into a valid OBJ identifier."""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_")
    return cleaned or "combined"


def format_float(val_str: str, decimals: int) -> str:
    """Format float string to fixed decimals, stripping trailing zeros and '-0'."""
    s = f"{float(val_str):.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _resolve_index(raw: str, offset: int, cur_count: int) -> tuple[int, bool]:
    """Resolve positive or negative OBJ index and validate range."""
    idx = int(raw)
    resolved = (offset + cur_count + 1 + idx) if idx < 0 else (idx + offset)
    valid = 1 <= resolved <= offset + cur_count
    return resolved, valid


def _offset_face_token(
    tok: str,
    v_off: int,
    cur_v: int,
    vt_off: int,
    cur_vt: int,
    vn_off: int,
    cur_vn: int,
    strip_vn: bool = False,
) -> tuple[str, int]:
    """Offset v/vt/vn indices in a single OBJ face vertex token."""
    comps = tok.split("/")
    bad = 0

    vi, ok = _resolve_index(comps[0], v_off, cur_v)
    if not ok:
        bad += 1

    if len(comps) == 1:
        return str(vi), bad

    vti = ""
    if comps[1]:
        vt_val, ok = _resolve_index(comps[1], vt_off, cur_vt)
        if not ok:
            bad += 1
        vti = str(vt_val)

    if len(comps) == 2 or strip_vn:
        return (f"{vi}/{vti}" if vti else str(vi)), bad

    vni = ""
    if comps[2]:
        vn_val, ok = _resolve_index(comps[2], vn_off, cur_vn)
        if not ok:
            bad += 1
        vni = str(vn_val)

    return f"{vi}/{vti}/{vni}", bad


def _write_mtl(mtl_path: Path, texture_filename: str) -> None:
    """Write a standard single-texture MTL file."""
    content = (
        "newmtl material_0\n"
        "Ka 1.0 1.0 1.0\n"
        "Kd 1.0 1.0 1.0\n"
        "Ks 0.0 0.0 0.0\n"
        "d 1.0\n"
        "illum 1\n"
        f"map_Kd {texture_filename}\n"
    )
    mtl_path.write_text(content, encoding="utf-8")


def _write_vertex_line(
    tag: str,
    parts: list[str],
    trim: bool,
    decimals: int,
    expected_dims: int,
) -> str:
    """Format a v, vt, or vn OBJ line cleanly."""
    coords = parts[1 : 1 + expected_dims]
    if trim:
        formatted = " ".join(format_float(c, decimals) for c in coords)
    else:
        formatted = " ".join(coords)
    return f"{tag} {formatted}\n"


def _rewrite_obj_precision(
    src_obj: Path,
    dst_obj: Path,
    v_dec: int,
    vt_dec: int,
    vn_dec: int,
    strip_vn: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int, int, int]:
    """Stream src_obj to dst_obj while trimming float precision (and optionally stripping vn)."""
    tmp_path = dst_obj.with_name(dst_obj.name + ".tmp.obj")
    nv = nvt = nvn = nf = 0
    try:
        with src_obj.open("r", encoding="utf-8", errors="replace") as fin, tmp_path.open(
            "w", encoding="utf-8"
        ) as fout:
            for line in fin:
                if cancel_check and (nv + nf) % 25000 == 0 and cancel_check():
                    raise InterruptedError("Operation cancelled by user.")
                stripped = line.strip()
                if not stripped:
                    continue
                parts = stripped.split()
                tag = parts[0]
                if tag == "v" and len(parts) >= 4:
                    fout.write(_write_vertex_line("v", parts, True, v_dec, 3))
                    nv += 1
                elif tag == "vt" and len(parts) >= 3:
                    fout.write(_write_vertex_line("vt", parts, True, vt_dec, 2))
                    nvt += 1
                elif tag == "vn" and len(parts) >= 4:
                    if not strip_vn:
                        fout.write(_write_vertex_line("vn", parts, True, vn_dec, 3))
                        nvn += 1
                elif tag == "f" and len(parts) >= 4:
                    if strip_vn:
                        new_toks = []
                        for tok in parts[1:]:
                            c = tok.split("/")
                            if len(c) >= 2 and c[1]:
                                new_toks.append(f"{c[0]}/{c[1]}")
                            else:
                                new_toks.append(c[0])
                        fout.write("f " + " ".join(new_toks) + "\n")
                    else:
                        fout.write("f " + " ".join(parts[1:]) + "\n")
                    nf += 1
                else:
                    fout.write(stripped + "\n")
        os.replace(tmp_path, dst_obj)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return nv, nvt, nvn, nf


def compress_obj_file(
    src_obj: Path,
    dst_obj: Path | None = None,
    v_decimals: int = 6,
    vt_decimals: int = 6,
    vn_decimals: int = 4,
    target_max_mb: float | None = None,
    allow_strip_normals: bool = False,
    progress_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> CompressResult:
    """Compress an existing OBJ file via precision trimming (and optional MB target)."""
    dst = dst_obj or src_obj
    before_bytes = src_obj.stat().st_size

    steps: list[tuple[int, int, int, bool, str]] = [
        (v_decimals, vt_decimals, vn_decimals, False, f"v={v_decimals}, vt={vt_decimals}, vn={vn_decimals}")
    ]
    if target_max_mb is not None and target_max_mb > 0:
        for vd, vtd, vnd in [(5, 5, 3), (4, 4, 3)]:
            if vd < v_decimals or vtd < vt_decimals or vnd < vn_decimals:
                steps.append((vd, vtd, vnd, False, f"v={vd}, vt={vtd}, vn={vnd}"))
        if allow_strip_normals:
            steps.append((4, 4, 3, True, "v=4, vt=4, stripped vn"))

    target_bytes = int(target_max_mb * 1024 * 1024) if (target_max_mb and target_max_mb > 0) else None
    nv = nvt = nvn = nf = 0
    note = steps[0][4]
    current_src = src_obj

    for idx, (vd, vtd, vnd, strip_vn, label) in enumerate(steps):
        if progress_cb and idx > 0:
            progress_cb(f"File still exceeds {target_max_mb:.1f} MiB; retrying with {label}...")
        nv, nvt, nvn, nf = _rewrite_obj_precision(
            current_src,
            dst,
            v_dec=vd,
            vt_dec=vtd,
            vn_dec=vnd,
            strip_vn=strip_vn,
            cancel_check=cancel_check,
        )
        note = label
        current_src = dst
        after_bytes = dst.stat().st_size
        if target_bytes is None or after_bytes <= target_bytes:
            return CompressResult(
                output_path=dst,
                before_bytes=before_bytes,
                after_bytes=after_bytes,
                v_count=nv,
                vt_count=nvt,
                vn_count=nvn,
                f_count=nf,
                compression_note=note,
                hit_target=True,
            )

    after_bytes = dst.stat().st_size
    return CompressResult(
        output_path=dst,
        before_bytes=before_bytes,
        after_bytes=after_bytes,
        v_count=nv,
        vt_count=nvt,
        vn_count=nvn,
        f_count=nf,
        compression_note=note,
        hit_target=(target_bytes is None or after_bytes <= target_bytes),
    )


def merge_obj_parts(
    parts: list[Path],
    out_obj: Path,
    options: MergeOptions | None = None,
    png_files: list[Path] | None = None,
    object_name: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> MergeResult:
    """Merge multiple OBJ parts into one unified OBJ with valid offset indices."""
    if not parts:
        raise ValueError("No OBJ input parts provided to merge.")
    opts = options or MergeOptions()
    pngs = png_files or []
    obj_id = sanitize_obj_name(object_name or out_obj.parent.name)

    has_single_tex = opts.create_mtl and len(pngs) == 1
    mtl_path: Path | None = None
    if has_single_tex:
        mtl_path = out_obj.with_name(Path(opts.output_filename).stem + ".mtl")
        _write_mtl(mtl_path, pngs[0].name)

    tmp_obj = out_obj.with_name(out_obj.name + ".tmp.obj")
    v_off = vt_off = vn_off = 0
    tot_v = tot_vt = tot_vn = tot_f = bad_idx = 0

    try:
        with tmp_obj.open("w", encoding="utf-8") as out:
            if has_single_tex and mtl_path is not None:
                out.write(f"mtllib {mtl_path.name}\n")
            out.write(f"o {obj_id}\n")
            if has_single_tex:
                out.write("usemtl material_0\n")
            out.write("s 1\n")

            for idx, part_path in enumerate(parts, start=1):
                if cancel_check and cancel_check():
                    raise InterruptedError("Merge cancelled by user.")
                if progress_cb:
                    progress_cb(f"Merging chunk {idx}/{len(parts)}: {part_path.name}")

                cv = cvt = cvn = cf = 0
                with part_path.open("r", encoding="utf-8", errors="replace") as fin:
                    for line in fin:
                        stripped = line.strip()
                        if not stripped or stripped.startswith("#"):
                            continue
                        tokens = stripped.split()
                        tag = tokens[0]
                        if tag == "v" and len(tokens) >= 4:
                            out.write(
                                _write_vertex_line("v", tokens, opts.trim_precision, opts.v_decimals, 3)
                            )
                            cv += 1
                        elif tag == "vt" and len(tokens) >= 3:
                            out.write(
                                _write_vertex_line("vt", tokens, opts.trim_precision, opts.vt_decimals, 2)
                            )
                            cvt += 1
                        elif tag == "vn" and len(tokens) >= 4:
                            out.write(
                                _write_vertex_line("vn", tokens, opts.trim_precision, opts.vn_decimals, 3)
                            )
                            cvn += 1
                        elif tag == "f" and len(tokens) >= 4:
                            new_toks: list[str] = []
                            for tok in tokens[1:]:
                                fixed_tok, bad = _offset_face_token(
                                    tok, v_off, cv, vt_off, cvt, vn_off, cvn
                                )
                                bad_idx += bad
                                new_toks.append(fixed_tok)
                            out.write("f " + " ".join(new_toks) + "\n")
                            cf += 1

                v_off += cv
                vt_off += cvt
                vn_off += cvn
                tot_v += cv
                tot_vt += cvt
                tot_vn += cvn
                tot_f += cf

        os.replace(tmp_obj, out_obj)
    except Exception:
        if tmp_obj.exists():
            tmp_obj.unlink(missing_ok=True)
        raise

    out_bytes = out_obj.stat().st_size
    note = (
        f"v={opts.v_decimals}, vt={opts.vt_decimals}, vn={opts.vn_decimals}"
        if opts.trim_precision
        else "full precision"
    )
    hit_target = True

    if opts.target_max_mb is not None and opts.target_max_mb > 0:
        target_bytes = int(opts.target_max_mb * 1024 * 1024)
        if out_bytes > target_bytes:
            comp = compress_obj_file(
                out_obj,
                dst_obj=out_obj,
                v_decimals=opts.v_decimals if opts.trim_precision else 6,
                vt_decimals=opts.vt_decimals if opts.trim_precision else 6,
                vn_decimals=opts.vn_decimals if opts.trim_precision else 4,
                target_max_mb=opts.target_max_mb,
                allow_strip_normals=opts.allow_strip_normals_for_target,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
            out_bytes = comp.after_bytes
            tot_vn = comp.vn_count
            note = comp.compression_note
            hit_target = comp.hit_target

    return MergeResult(
        output_path=out_obj,
        mtl_path=mtl_path,
        parts_used=len(parts),
        v_count=tot_v,
        vt_count=tot_vt,
        vn_count=tot_vn,
        f_count=tot_f,
        bad_indices=bad_idx,
        output_bytes=out_bytes,
        compression_note=note,
        hit_target=hit_target,
    )
