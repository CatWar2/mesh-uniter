"""Background QThread workers so scanning, combining, and Blender repair never freeze the UI."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6 import QtCore

from ..core.cleanup import CleanupResult, run_cleanup
from ..core.pipeline import ModelRunOutcome, PipelineConfig, process_model_folder
from ..core.scanner import ModelFolder, scan_models
from ..core.watertight import WatertightOptions, WatertightResult, run_blender_watertight


class BaseWorker(QtCore.QThread):
    """QThread base with thread-safe cancellation and logging signals."""

    log_message = QtCore.Signal(str)
    progress_changed = QtCore.Signal(int, int)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()


class ScanWorker(BaseWorker):
    """Scan a root folder asynchronously."""

    scan_finished = QtCore.Signal(list)
    scan_failed = QtCore.Signal(str)

    def __init__(
        self,
        root_path: Path,
        recursive: bool,
        deduplicate: bool,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.root_path = root_path
        self.recursive = recursive
        self.deduplicate = deduplicate

    def run(self) -> None:
        try:
            folders = scan_models(
                self.root_path,
                recursive=self.recursive,
                deduplicate=self.deduplicate,
                progress_cb=self.log_message.emit,
                cancel_check=self.is_cancelled,
            )
            self.scan_finished.emit(folders)
        except Exception as exc:
            self.scan_failed.emit(str(exc))


class PipelineWorker(BaseWorker):
    """Run combine, compression, and/or watertight repair across selected ModelFolders."""

    row_started = QtCore.Signal(int)
    row_finished = QtCore.Signal(int, object)  # index, ModelRunOutcome
    batch_finished = QtCore.Signal(bool)  # cancelled flag

    def __init__(
        self,
        items: list[tuple[int, ModelFolder]],
        config: PipelineConfig,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.items = items
        self.config = config

    def run(self) -> None:
        total = len(self.items)
        self.progress_changed.emit(0, total)
        for step_idx, (row_idx, mf) in enumerate(self.items, start=1):
            if self.is_cancelled():
                self.batch_finished.emit(True)
                return
            self.row_started.emit(row_idx)
            outcome: ModelRunOutcome = process_model_folder(
                mf,
                self.config,
                progress_cb=self.log_message.emit,
                cancel_check=self.is_cancelled,
            )
            self.row_finished.emit(row_idx, outcome)
            self.progress_changed.emit(step_idx, total)
        self.batch_finished.emit(self.is_cancelled())


class InspectWorker(BaseWorker):
    """Inspect watertightness of selected models via Blender without modifying files."""

    row_started = QtCore.Signal(int)
    row_finished = QtCore.Signal(int, object, str)  # row_idx, WatertightResult|None, err
    batch_finished = QtCore.Signal(bool)

    def __init__(
        self,
        items: list[tuple[int, ModelFolder]],
        options: WatertightOptions,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.items = items
        self.options = options

    def run(self) -> None:
        total = len(self.items)
        self.progress_changed.emit(0, total)
        for step_idx, (row_idx, mf) in enumerate(self.items, start=1):
            if self.is_cancelled():
                self.batch_finished.emit(True)
                return
            self.row_started.emit(row_idx)
            src = mf.watertight_path or mf.primary_watertight_source
            if src is None:
                msg = f"[{mf.rel_name}] No combined.obj or single source OBJ to inspect."
                self.log_message.emit(msg)
                self.row_finished.emit(row_idx, None, "No single OBJ to inspect (combine first)")
                self.progress_changed.emit(step_idx, total)
                continue
            try:
                self.log_message.emit(f"[{mf.rel_name}] Inspecting {src.name} in Blender...")
                res: WatertightResult = run_blender_watertight(
                    src,
                    mode="inspect",
                    options=self.options,
                    progress_cb=self.log_message.emit,
                    cancel_check=self.is_cancelled,
                )
                self.row_finished.emit(row_idx, res, "")
            except Exception as exc:
                self.log_message.emit(f"[{mf.rel_name}] Inspect error: {exc}")
                self.row_finished.emit(row_idx, None, str(exc))
            self.progress_changed.emit(step_idx, total)
        self.batch_finished.emit(self.is_cancelled())


class CleanupWorker(BaseWorker):
    """Delete verified model_*.obj chunks in background."""

    cleanup_finished = QtCore.Signal(object)  # CleanupResult

    def __init__(self, folders: list[ModelFolder], parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.folders = folders

    def run(self) -> None:
        res: CleanupResult = run_cleanup(
            self.folders,
            require_combined=True,
            dry_run=False,
            progress_cb=self.log_message.emit,
        )
        self.cleanup_finished.emit(res)
