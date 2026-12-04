"""Discover 3D model folders, naturally sort OBJ chunks, and deduplicate geometry."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

SPLIT_CHUNK_RE = re.compile(r"^model_\d+\.obj$", re.IGNORECASE)
GENERATED_OBJ_NAMES = {"combined.obj", "combined_watertight.obj"}


def natural_sort_key(text: str) -> list[int | str]:
    """Return a sort key that orders embedded integers numerically."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", text)]


def is_generated_obj(filename: str) -> bool:
    """Return True if filename is an output/temporary OBJ produced by Mesh Uniter."""
    low = filename.lower()
    return (
        low in GENERATED_OBJ_NAMES
        or low.endswith(".tmp.obj")
        or low.endswith("_watertight.obj")
    )


def hash_obj_geometry(path: Path) -> str:
    """Hash an OBJ file's mesh data while ignoring object/material header lines."""
    digest = hashlib.md5()
    with path.open("rb") as fp:
        for line in fp:
            stripped = line.rstrip(b"\r\n")
            if stripped.startswith((b"mtllib ", b"o ")):
                continue
            digest.update(stripped)
            digest.update(b"\n")
    return digest.hexdigest()


@dataclass
class ModelFolder:
    """Metadata and deduplication summary for a single model folder."""

    folder_path: Path
    rel_name: str
    part_files: list[Path] = field(default_factory=list)
    unique_files: list[Path] = field(default_factory=list)
    duplicate_groups: list[list[Path]] = field(default_factory=list)
    cleanup_candidates: list[Path] = field(default_factory=list)
    png_files: list[Path] = field(default_factory=list)
    mtl_files: list[Path] = field(default_factory=list)
    total_input_bytes: int = 0
    combined_path: Path | None = None
    combined_bytes: int = 0
    watertight_path: Path | None = None
    watertight_bytes: int = 0

    @property
    def parts_total(self) -> int:
        return len(self.part_files)

    @property
    def parts_unique(self) -> int:
        return len(self.unique_files)

    @property
    def has_duplicates(self) -> bool:
        return self.parts_total > self.parts_unique

    @property
    def cleanup_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.cleanup_candidates if p.exists())

    @property
    def primary_watertight_source(self) -> Path | None:
        """Best existing OBJ file to feed into watertight repair."""
        if self.combined_path and self.combined_path.is_file() and self.combined_bytes > 0:
            return self.combined_path
        if len(self.unique_files) == 1:
            return self.unique_files[0]
        return None


def _inspect_directory(
    dirpath: Path,
    root: Path,
    deduplicate: bool = True,
) -> ModelFolder | None:
    """Inspect one directory and return a ModelFolder if it contains OBJ models."""
    try:
        entries = sorted(os.scandir(dirpath), key=lambda e: natural_sort_key(e.name))
    except OSError:
        return None

    part_files: list[Path] = []
    png_files: list[Path] = []
    mtl_files: list[Path] = []
    combined_path: Path | None = None
    combined_bytes = 0
    watertight_path: Path | None = None
    watertight_bytes = 0

    for entry in entries:
        if not entry.is_file():
            continue
        low = entry.name.lower()
        p = Path(entry.path)
        if low == "combined.obj":
            combined_path = p
            combined_bytes = entry.stat().st_size
        elif low == "combined_watertight.obj":
            watertight_path = p
            watertight_bytes = entry.stat().st_size
        elif low.endswith(".obj") and not is_generated_obj(entry.name):
            part_files.append(p)
        elif low.endswith(".png"):
            png_files.append(p)
        elif low.endswith(".mtl"):
            mtl_files.append(p)

    if not part_files and combined_path is None and watertight_path is None:
        return None

    cleanup_candidates = [p for p in part_files if SPLIT_CHUNK_RE.match(p.name)]
    total_input_bytes = sum(p.stat().st_size for p in part_files)

    if deduplicate and len(part_files) > 1:
        groups_by_hash: dict[str, list[Path]] = {}
        unique_files: list[Path] = []
        for p in part_files:
            h = hash_obj_geometry(p)
            if h not in groups_by_hash:
                groups_by_hash[h] = [p]
                unique_files.append(p)
            else:
                groups_by_hash[h].append(p)
        duplicate_groups = [g for g in groups_by_hash.values() if len(g) > 1]
    else:
        unique_files = list(part_files)
        duplicate_groups = []

    rel = "." if dirpath.resolve() == root.resolve() else str(dirpath.relative_to(root))
    if rel == ".":
        rel = dirpath.name or str(dirpath)

    return ModelFolder(
        folder_path=dirpath,
        rel_name=rel,
        part_files=part_files,
        unique_files=unique_files,
        duplicate_groups=duplicate_groups,
        cleanup_candidates=cleanup_candidates,
        png_files=png_files,
        mtl_files=mtl_files,
        total_input_bytes=total_input_bytes,
        combined_path=combined_path,
        combined_bytes=combined_bytes,
        watertight_path=watertight_path,
        watertight_bytes=watertight_bytes,
    )


def scan_models(
    root_path: Path,
    recursive: bool = True,
    deduplicate: bool = True,
    progress_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[ModelFolder]:
    """Scan root_path for OBJ model folders (either single folder or recursive batch)."""
    root = Path(root_path).expanduser().resolve()
    if not root.exists():
        raise FileNotFoundError(f"Path does not exist: {root}")

    if root.is_file():
        root = root.parent
        recursive = False

    dirs_to_scan: list[Path] = []
    if recursive:
        for dirpath, dirnames, _ in os.walk(root):
            dirnames.sort(key=natural_sort_key)
            dirs_to_scan.append(Path(dirpath))
    else:
        dirs_to_scan.append(root)

    results: list[ModelFolder] = []
    for d in dirs_to_scan:
        if cancel_check and cancel_check():
            break
        if progress_cb:
            progress_cb(f"Scanning {d}...")
        mf = _inspect_directory(d, root=root, deduplicate=deduplicate)
        if mf is not None:
            results.append(mf)

    return results
