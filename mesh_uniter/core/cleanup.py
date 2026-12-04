"""Safe cleanup of old split/duplicate model_*.obj chunk files."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .scanner import SPLIT_CHUNK_RE, ModelFolder, natural_sort_key


@dataclass
class FolderCleanupPlan:
    """Cleanup plan for a single model folder."""

    folder: Path
    rel_name: str
    files_to_delete: list[Path]
    bytes_to_free: int
    skipped_reason: str | None = None


@dataclass
class CleanupResult:
    """Summary of cleanup preview or execution."""

    plans: list[FolderCleanupPlan] = field(default_factory=list)
    deleted_files: int = 0
    freed_bytes: int = 0
    skipped_folders: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def planned_files(self) -> int:
        return sum(len(p.files_to_delete) for p in self.plans if not p.skipped_reason)

    @property
    def planned_bytes(self) -> int:
        return sum(p.bytes_to_free for p in self.plans if not p.skipped_reason)


def find_cleanup_targets(folder: Path, require_combined: bool = True) -> tuple[list[Path], str | None]:
    """Find model_*.obj files inside folder, guarding against missing combined.obj."""
    resolved_folder = folder.resolve()
    if require_combined:
        combined = resolved_folder / "combined.obj"
        if not (combined.is_file() and combined.stat().st_size > 0):
            return [], "combined.obj missing or empty"

    targets: list[Path] = []
    for entry in sorted(resolved_folder.iterdir(), key=lambda p: natural_sort_key(p.name)):
        if not entry.is_file():
            continue
        if entry.resolve().parent != resolved_folder:
            continue
        if SPLIT_CHUNK_RE.match(entry.name):
            targets.append(entry)
    return targets, None


def preview_cleanup(
    folders: list[ModelFolder],
    require_combined: bool = True,
) -> CleanupResult:
    """Compute a dry-run cleanup summary without deleting any files."""
    result = CleanupResult()
    for mf in folders:
        targets, reason = find_cleanup_targets(mf.folder_path, require_combined=require_combined)
        if reason:
            if mf.cleanup_candidates:
                result.skipped_folders.append((mf.folder_path, reason))
                result.plans.append(
                    FolderCleanupPlan(
                        folder=mf.folder_path,
                        rel_name=mf.rel_name,
                        files_to_delete=[],
                        bytes_to_free=0,
                        skipped_reason=reason,
                    )
                )
            continue
        if not targets:
            continue
        total_b = sum(p.stat().st_size for p in targets)
        result.plans.append(
            FolderCleanupPlan(
                folder=mf.folder_path,
                rel_name=mf.rel_name,
                files_to_delete=targets,
                bytes_to_free=total_b,
            )
        )
    return result


def run_cleanup(
    folders: list[ModelFolder],
    require_combined: bool = True,
    dry_run: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> CleanupResult:
    """Delete old model_*.obj files in each folder where combined.obj is verified present."""
    plan_res = preview_cleanup(folders, require_combined=require_combined)
    if dry_run:
        return plan_res

    for plan in plan_res.plans:
        if plan.skipped_reason:
            if progress_cb:
                progress_cb(f"SKIP {plan.rel_name}: {plan.skipped_reason}")
            continue
        removed_here = 0
        freed_here = 0
        for p in plan.files_to_delete:
            if not p.exists():
                continue
            sz = p.stat().st_size
            p.unlink()
            removed_here += 1
            freed_here += sz
            plan_res.deleted_files += 1
            plan_res.freed_bytes += sz
        if progress_cb and removed_here:
            progress_cb(
                f"Cleaned {plan.rel_name}: removed {removed_here} model_*.obj files "
                f"({freed_here / (1024 * 1024):.2f} MiB freed)"
            )
    return plan_res
