"""PySide6 main window for Mesh Uniter."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from ..core.cleanup import preview_cleanup
from ..core.obj_ops import MergeOptions
from ..core.pipeline import ModelRunOutcome, PipelineConfig, format_bytes
from ..core.scanner import ModelFolder
from ..core.watertight import WatertightOptions, WatertightResult, find_blender_executable
from .worker import CleanupWorker, InspectWorker, PipelineWorker, ScanWorker

ICON_PATH = Path(__file__).resolve().parent.parent.parent / "assets" / "mesh-uniter.svg"

STYLESHEET = """
QMainWindow, QWidget {
    background-color: #141922;
    color: #e6edf3;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #2a3342;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #9dc4ff;
    background-color: #19202b;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background-color: #0f131a;
    border: 1px solid #2e3848;
    border-radius: 6px;
    padding: 5px 8px;
    color: #e6edf3;
    selection-background-color: #2b5b9e;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: #58a6ff;
}
QPushButton {
    background-color: #232c3b;
    border: 1px solid #354154;
    border-radius: 6px;
    padding: 6px 14px;
    color: #e6edf3;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #2c374a;
    border-color: #4c5d78;
}
QPushButton:pressed {
    background-color: #1b222e;
}
QPushButton:disabled {
    background-color: #181e28;
    color: #6b7688;
    border-color: #232a36;
}
QPushButton#primaryBtn {
    background-color: #238636;
    border-color: #2ea043;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: #2ea043;
}
QPushButton#primaryBtn:disabled {
    background-color: #1a3824;
    color: #7c9684;
    border-color: #22442c;
}
QPushButton#dangerBtn {
    background-color: #5b2228;
    border-color: #8b333c;
    color: #ffd7da;
}
QPushButton#dangerBtn:hover {
    background-color: #782c34;
}
QPushButton#dangerBtn:disabled {
    background-color: #2a1c1f;
    color: #7d6164;
    border-color: #3a2629;
}
QTableWidget {
    background-color: #0f131a;
    alternate-background-color: #141a23;
    border: 1px solid #2a3342;
    border-radius: 6px;
    gridline-color: #202836;
    selection-background-color: #1f3d66;
}
QHeaderView::section {
    background-color: #1b2330;
    color: #b7c5d8;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #2a3342;
    border-right: 1px solid #222b38;
    font-weight: 600;
}
QProgressBar {
    background-color: #0f131a;
    border: 1px solid #2a3342;
    border-radius: 6px;
    text-align: center;
    height: 20px;
}
QProgressBar::chunk {
    background-color: #2ea043;
    border-radius: 5px;
}
QCheckBox {
    spacing: 7px;
}
"""


class MainWindow(QtWidgets.QMainWindow):
    """Main desktop window for Mesh Uniter."""

    def __init__(self, initial_path: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Mesh Uniter — OBJ Deduplicator, Merger, Compressor & Watertight Repair")
        self.resize(1260, 840)
        self.setAcceptDrops(True)
        if ICON_PATH.is_file():
            self.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))

        self._folders: list[ModelFolder] = []
        self._outcomes: dict[Path, ModelRunOutcome] = {}
        self._inspections: dict[Path, WatertightResult] = {}
        self._worker: QtCore.QThread | None = None
        self._pending_cleanup_after_run = False

        self._build_ui()
        self._refresh_blender_status()

        if initial_path is not None:
            self.path_edit.setText(str(initial_path))
            QtCore.QTimer.singleShot(100, self.start_scan)

    # ------------------------------------------------------------------ UI setup

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root_layout = QtWidgets.QVBoxLayout(central)
        root_layout.setContentsMargins(14, 14, 14, 14)
        root_layout.setSpacing(10)

        # 1. Path & scan bar
        top_bar = QtWidgets.QHBoxLayout()
        top_bar.addWidget(QtWidgets.QLabel("Folder:"))
        self.path_edit = QtWidgets.QLineEdit()
        self.path_edit.setPlaceholderText(
            "Drop a model folder (or parent batch folder) here, or click Browse..."
        )
        self.path_edit.returnPressed.connect(self.start_scan)
        top_bar.addWidget(self.path_edit, stretch=1)

        self.browse_btn = QtWidgets.QPushButton("Browse…")
        self.browse_btn.clicked.connect(self._choose_folder)
        top_bar.addWidget(self.browse_btn)

        self.recursive_cb = QtWidgets.QCheckBox("Recursive (batch subfolders)")
        self.recursive_cb.setChecked(True)
        top_bar.addWidget(self.recursive_cb)

        self.scan_btn = QtWidgets.QPushButton("Scan")
        self.scan_btn.clicked.connect(self.start_scan)
        top_bar.addWidget(self.scan_btn)
        root_layout.addLayout(top_bar)

        # 2. Options cards
        opts_layout = QtWidgets.QHBoxLayout()
        opts_layout.setSpacing(10)
        opts_layout.addWidget(self._build_combine_group(), stretch=1)
        opts_layout.addWidget(self._build_compress_group(), stretch=1)
        opts_layout.addWidget(self._build_watertight_group(), stretch=2)
        root_layout.addLayout(opts_layout)

        # 3. Main splitter (table top/left + details & log bottom/right)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)

        # Table card
        table_wrap = QtWidgets.QWidget()
        table_vbox = QtWidgets.QVBoxLayout(table_wrap)
        table_vbox.setContentsMargins(0, 0, 0, 0)
        table_vbox.setSpacing(6)

        sel_bar = QtWidgets.QHBoxLayout()
        self.summary_label = QtWidgets.QLabel("No folder scanned yet. Drop a folder onto this window to start.")
        self.summary_label.setStyleSheet("color: #9fb1c8; font-weight: 500;")
        sel_bar.addWidget(self.summary_label, stretch=1)

        for label, fn in (
            ("Select All", lambda: self._set_all_checked(True)),
            ("Select None", lambda: self._set_all_checked(False)),
            ("Select Uncombined", self._select_uncombined),
        ):
            btn = QtWidgets.QPushButton(label)
            btn.setFixedHeight(26)
            btn.clicked.connect(fn)
            sel_bar.addWidget(btn)
        table_vbox.addLayout(sel_bar)

        self.table = QtWidgets.QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Model Folder", "Parts (Unique/Total)", "Input Size", "Textures", "Outputs", "model_*.obj", "Status"]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.itemSelectionChanged.connect(self._update_details_panel)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for col in range(1, 7):
            hdr.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(6, 210)
        table_vbox.addWidget(self.table)
        splitter.addWidget(table_wrap)

        # Bottom splitter: Details + Log
        bottom_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        details_group = QtWidgets.QGroupBox("Selected Model Details")
        details_layout = QtWidgets.QVBoxLayout(details_group)
        self.details_text = QtWidgets.QPlainTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        self.details_text.setPlainText("Select a row above to inspect chunks, textures, and mesh verification stats.")
        details_layout.addWidget(self.details_text)
        bottom_splitter.addWidget(details_group)

        log_group = QtWidgets.QGroupBox("Live Log")
        log_layout = QtWidgets.QVBoxLayout(log_group)
        self.log_text = QtWidgets.QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        log_layout.addWidget(self.log_text)
        log_btn_row = QtWidgets.QHBoxLayout()
        log_btn_row.addStretch(1)
        clear_log_btn = QtWidgets.QPushButton("Clear Log")
        clear_log_btn.clicked.connect(self.log_text.clear)
        log_btn_row.addWidget(clear_log_btn)
        log_layout.addLayout(log_btn_row)
        bottom_splitter.addWidget(log_group)
        bottom_splitter.setSizes([430, 790])

        splitter.addWidget(bottom_splitter)
        splitter.setSizes([380, 260])
        root_layout.addWidget(splitter, stretch=1)

        # 4. Action bar & progress
        action_bar = QtWidgets.QHBoxLayout()
        self.inspect_btn = QtWidgets.QPushButton("Inspect Watertightness")
        self.inspect_btn.clicked.connect(self.start_inspect)
        action_bar.addWidget(self.inspect_btn)

        self.cleanup_btn = QtWidgets.QPushButton("Clean Up model_*.obj…")
        self.cleanup_btn.setObjectName("dangerBtn")
        self.cleanup_btn.clicked.connect(lambda: self.confirm_and_cleanup(self._checked_folders()))
        action_bar.addWidget(self.cleanup_btn)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m")
        action_bar.addWidget(self.progress_bar, stretch=1)

        self.cancel_btn = QtWidgets.QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_worker)
        action_bar.addWidget(self.cancel_btn)

        self.cleanup_after_cb = QtWidgets.QCheckBox("Clean up model_*.obj after run")
        self.cleanup_after_cb.setToolTip("Prompts for confirmation after combining succeeds.")
        action_bar.addWidget(self.cleanup_after_cb)

        self.run_btn = QtWidgets.QPushButton("Run Pipeline")
        self.run_btn.setObjectName("primaryBtn")
        self.run_btn.clicked.connect(self.start_pipeline)
        action_bar.addWidget(self.run_btn)

        root_layout.addLayout(action_bar)

    def _build_combine_group(self) -> QtWidgets.QGroupBox:
        grp = QtWidgets.QGroupBox("1. Combine & Deduplicate")
        vbox = QtWidgets.QVBoxLayout(grp)
        self.combine_cb = QtWidgets.QCheckBox("Combine parts → combined.obj")
        self.combine_cb.setChecked(True)
        self.dedup_cb = QtWidgets.QCheckBox("Deduplicate identical chunks")
        self.dedup_cb.setChecked(True)
        self.dedup_cb.toggled.connect(self._on_dedup_toggled)
        self.mtl_cb = QtWidgets.QCheckBox("Create combined.mtl (when 1 PNG)")
        self.mtl_cb.setChecked(True)
        self.compress_existing_cb = QtWidgets.QCheckBox("Compress existing combined.obj")
        self.compress_existing_cb.setChecked(True)
        self.compress_existing_cb.setToolTip(
            "When a folder only has combined.obj (no split parts), trim its precision in-place."
        )
        for w in (self.combine_cb, self.dedup_cb, self.mtl_cb, self.compress_existing_cb):
            vbox.addWidget(w)
        vbox.addStretch(1)
        return grp

    def _build_compress_group(self) -> QtWidgets.QGroupBox:
        grp = QtWidgets.QGroupBox("2. Size & Float Precision")
        grid = QtWidgets.QGridLayout(grp)

        self.trim_cb = QtWidgets.QCheckBox("Trim float precision (lossless compact)")
        self.trim_cb.setChecked(True)
        self.trim_cb.toggled.connect(self._toggle_precision_inputs)
        grid.addWidget(self.trim_cb, 0, 0, 1, 6)

        grid.addWidget(QtWidgets.QLabel("v dec:"), 1, 0)
        self.v_dec_spin = QtWidgets.QSpinBox()
        self.v_dec_spin.setRange(2, 12)
        self.v_dec_spin.setValue(6)
        grid.addWidget(self.v_dec_spin, 1, 1)

        grid.addWidget(QtWidgets.QLabel("vt dec:"), 1, 2)
        self.vt_dec_spin = QtWidgets.QSpinBox()
        self.vt_dec_spin.setRange(2, 12)
        self.vt_dec_spin.setValue(6)
        grid.addWidget(self.vt_dec_spin, 1, 3)

        grid.addWidget(QtWidgets.QLabel("vn dec:"), 1, 4)
        self.vn_dec_spin = QtWidgets.QSpinBox()
        self.vn_dec_spin.setRange(2, 10)
        self.vn_dec_spin.setValue(4)
        grid.addWidget(self.vn_dec_spin, 1, 5)

        self.target_mb_cb = QtWidgets.QCheckBox("Cap size under (MiB):")
        self.target_mb_cb.setChecked(False)
        self.target_mb_cb.toggled.connect(lambda on: self.target_mb_spin.setEnabled(on))
        grid.addWidget(self.target_mb_cb, 2, 0, 1, 4)

        self.target_mb_spin = QtWidgets.QDoubleSpinBox()
        self.target_mb_spin.setRange(1.0, 2000.0)
        self.target_mb_spin.setValue(95.0)
        self.target_mb_spin.setDecimals(1)
        self.target_mb_spin.setEnabled(False)
        grid.addWidget(self.target_mb_spin, 2, 4, 1, 2)

        self.strip_vn_cb = QtWidgets.QCheckBox("Allow stripping vn normals to fit cap")
        self.strip_vn_cb.setChecked(False)
        grid.addWidget(self.strip_vn_cb, 3, 0, 1, 6)

        grid.setRowStretch(4, 1)
        return grp

    def _build_watertight_group(self) -> QtWidgets.QGroupBox:
        grp = QtWidgets.QGroupBox("3. Watertight Repair (Blender)")
        grid = QtWidgets.QGridLayout(grp)

        self.watertight_cb = QtWidgets.QCheckBox("Make watertight → combined_watertight.obj")
        self.watertight_cb.setChecked(True)
        grid.addWidget(self.watertight_cb, 0, 0, 1, 4)

        self.blender_status_lbl = QtWidgets.QLabel("")
        self.blender_status_lbl.setStyleSheet("color: #8b9bb0; font-size: 12px;")
        grid.addWidget(self.blender_status_lbl, 0, 4, 1, 2)

        grid.addWidget(QtWidgets.QLabel("Merge dist:"), 1, 0)
        self.merge_dist_combo = QtWidgets.QComboBox()
        self.merge_dist_combo.addItems(["1e-5", "1e-4", "1e-3", "1e-6"])
        self.merge_dist_combo.setEditable(True)
        grid.addWidget(self.merge_dist_combo, 1, 1)

        self.drop_shards_cb = QtWidgets.QCheckBox("Drop tiny shards (<1%)")
        self.drop_shards_cb.setChecked(True)
        grid.addWidget(self.drop_shards_cb, 1, 2, 1, 2)

        self.export_stl_cb = QtWidgets.QCheckBox("Also export .STL")
        self.export_stl_cb.setChecked(False)
        grid.addWidget(self.export_stl_cb, 1, 4, 1, 2)

        self.strip_uv_wt_cb = QtWidgets.QCheckBox("Strip UVs on watertight (smaller)")
        self.strip_uv_wt_cb.setChecked(True)
        grid.addWidget(self.strip_uv_wt_cb, 2, 0, 1, 3)

        self.voxel_fallback_cb = QtWidgets.QCheckBox("Voxel remesh fallback")
        self.voxel_fallback_cb.setChecked(False)
        self.voxel_fallback_cb.toggled.connect(lambda on: self.voxel_size_spin.setEnabled(on))
        grid.addWidget(self.voxel_fallback_cb, 2, 3, 1, 2)

        self.voxel_size_spin = QtWidgets.QDoubleSpinBox()
        self.voxel_size_spin.setDecimals(4)
        self.voxel_size_spin.setRange(0.0005, 0.5)
        self.voxel_size_spin.setSingleStep(0.001)
        self.voxel_size_spin.setValue(0.005)
        self.voxel_size_spin.setEnabled(False)
        grid.addWidget(self.voxel_size_spin, 2, 5)

        grid.addWidget(QtWidgets.QLabel("Blender:"), 3, 0)
        self.blender_path_edit = QtWidgets.QLineEdit()
        self.blender_path_edit.setPlaceholderText("Auto-detect blender")
        self.blender_path_edit.textChanged.connect(self._refresh_blender_status)
        grid.addWidget(self.blender_path_edit, 3, 1, 1, 4)

        b_btn = QtWidgets.QPushButton("Find…")
        b_btn.clicked.connect(self._choose_blender)
        grid.addWidget(b_btn, 3, 5)

        return grp

    # ------------------------------------------------------------------ Drag & Drop

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        urls = event.mimeData().urls()
        if not urls:
            return
        p = Path(urls[0].toLocalFile())
        if p.is_file():
            p = p.parent
        if p.is_dir():
            self.path_edit.setText(str(p))
            self.start_scan()

    # ------------------------------------------------------------------ Helpers

    def _toggle_precision_inputs(self, enabled: bool) -> None:
        self.v_dec_spin.setEnabled(enabled)
        self.vt_dec_spin.setEnabled(enabled)
        self.vn_dec_spin.setEnabled(enabled)

    def _on_dedup_toggled(self) -> None:
        if self._folders and self.path_edit.text().strip():
            self.start_scan()

    def _refresh_blender_status(self) -> None:
        pref = self.blender_path_edit.text().strip() or None
        found = find_blender_executable(pref)
        if found:
            self.blender_status_lbl.setText(f"Found: {found.name}")
            self.blender_status_lbl.setStyleSheet("color: #3fb950; font-size: 12px;")
        else:
            self.blender_status_lbl.setText("Blender not found")
            self.blender_status_lbl.setStyleSheet("color: #f85149; font-size: 12px;")

    def _choose_folder(self) -> None:
        start = self.path_edit.text().strip() or str(Path.home() / "Desktop")
        picked = QtWidgets.QFileDialog.getExistingDirectory(self, "Select Model or Batch Folder", start)
        if picked:
            self.path_edit.setText(picked)
            self.start_scan()

    def _choose_blender(self) -> None:
        picked, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Select Blender Executable", "/usr/bin")
        if picked:
            self.blender_path_edit.setText(picked)

    def _append_log(self, text: str) -> None:
        self.log_text.appendPlainText(text)
        sb = self.log_text.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _set_busy(self, busy: bool) -> None:
        for w in (
            self.scan_btn,
            self.browse_btn,
            self.run_btn,
            self.inspect_btn,
            self.cleanup_btn,
            self.recursive_cb,
        ):
            w.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)

    def _cancel_worker(self) -> None:
        if self._worker is not None and hasattr(self._worker, "cancel"):
            self._append_log("Cancelling current operation...")
            self._worker.cancel()

    def _build_pipeline_config(self) -> PipelineConfig:
        merge_dist_txt = self.merge_dist_combo.currentText().strip() or "1e-5"
        try:
            merge_dist = float(merge_dist_txt)
        except ValueError:
            merge_dist = 1e-5

        target_mb = float(self.target_mb_spin.value()) if self.target_mb_cb.isChecked() else None
        return PipelineConfig(
            do_combine=self.combine_cb.isChecked(),
            deduplicate=self.dedup_cb.isChecked(),
            compress_existing_combined=self.compress_existing_cb.isChecked(),
            merge_options=MergeOptions(
                trim_precision=self.trim_cb.isChecked(),
                v_decimals=self.v_dec_spin.value(),
                vt_decimals=self.vt_dec_spin.value(),
                vn_decimals=self.vn_dec_spin.value(),
                create_mtl=self.mtl_cb.isChecked(),
                target_max_mb=target_mb,
                allow_strip_normals_for_target=self.strip_vn_cb.isChecked(),
            ),
            do_watertight=self.watertight_cb.isChecked(),
            watertight_options=WatertightOptions(
                merge_dist=merge_dist,
                drop_small_islands=self.drop_shards_cb.isChecked(),
                export_uv=not self.strip_uv_wt_cb.isChecked(),
                export_stl=self.export_stl_cb.isChecked(),
                voxel_remesh_fallback=self.voxel_fallback_cb.isChecked(),
                voxel_size=float(self.voxel_size_spin.value()),
                blender_path=self.blender_path_edit.text().strip() or None,
            ),
        )

    # ------------------------------------------------------------------ Table management

    def _populate_table(self) -> None:
        self.table.setRowCount(0)
        for idx, mf in enumerate(self._folders):
            self.table.insertRow(idx)
            self._update_row_cells(idx, mf, status="Ready")
        total_parts = sum(m.parts_total for m in self._folders)
        total_unique = sum(m.parts_unique for m in self._folders)
        total_cleanup = sum(len(m.cleanup_candidates) for m in self._folders)
        self.summary_label.setText(
            f"Found {len(self._folders)} model folder(s) · "
            f"{total_unique}/{total_parts} unique/total parts · "
            f"{total_cleanup} model_*.obj cleanup file(s)"
        )
        if self._folders:
            self.table.selectRow(0)
        self._update_details_panel()

    def _update_row_cells(self, row: int, mf: ModelFolder, status: str | None = None) -> None:
        existing_item = self.table.item(row, 0)
        checked = (
            existing_item.checkState()
            if existing_item is not None
            else QtCore.Qt.CheckState.Checked
        )

        name_item = QtWidgets.QTableWidgetItem(mf.rel_name)
        name_item.setFlags(name_item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
        name_item.setCheckState(checked)
        self.table.setItem(row, 0, name_item)

        if mf.parts_total == 0:
            parts_txt = "combined only"
        elif mf.has_duplicates:
            parts_txt = f"{mf.parts_unique} / {mf.parts_total} (dupes)"
        else:
            parts_txt = f"{mf.parts_unique} / {mf.parts_total}"
        parts_item = QtWidgets.QTableWidgetItem(parts_txt)
        if mf.has_duplicates:
            parts_item.setForeground(QtGui.QColor("#d29922"))
        self.table.setItem(row, 1, parts_item)

        self.table.setItem(
            row, 2, QtWidgets.QTableWidgetItem(format_bytes(mf.total_input_bytes) if mf.total_input_bytes else "—")
        )

        if len(mf.png_files) == 1:
            tex_txt = "1 PNG (.mtl)"
        elif len(mf.png_files) > 1:
            tex_txt = f"{len(mf.png_files)} PNGs"
        else:
            tex_txt = "None"
        self.table.setItem(row, 3, QtWidgets.QTableWidgetItem(tex_txt))

        outs: list[str] = []
        if mf.combined_path and mf.combined_path.exists():
            outs.append(f"combined ({format_bytes(mf.combined_bytes)})")
        if mf.watertight_path and mf.watertight_path.exists():
            outs.append(f"watertight ({format_bytes(mf.watertight_bytes)})")
        self.table.setItem(row, 4, QtWidgets.QTableWidgetItem(", ".join(outs) if outs else "—"))

        clean_txt = (
            f"{len(mf.cleanup_candidates)} ({format_bytes(mf.cleanup_bytes)})"
            if mf.cleanup_candidates
            else "0"
        )
        self.table.setItem(row, 5, QtWidgets.QTableWidgetItem(clean_txt))

        if status is not None:
            st_item = QtWidgets.QTableWidgetItem(status)
            if "WATERTIGHT ✓" in status or status == "Done":
                st_item.setForeground(QtGui.QColor("#3fb950"))
            elif "ERROR" in status or "NOT WATERTIGHT" in status:
                st_item.setForeground(QtGui.QColor("#f85149"))
            elif "…" in status:
                st_item.setForeground(QtGui.QColor("#58a6ff"))
            self.table.setItem(row, 6, st_item)

    def _set_all_checked(self, checked: bool) -> None:
        state = QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item is not None:
                item.setCheckState(state)

    def _select_uncombined(self) -> None:
        for r, mf in enumerate(self._folders):
            item = self.table.item(r, 0)
            if item is not None:
                needs = mf.combined_path is None
                item.setCheckState(QtCore.Qt.CheckState.Checked if needs else QtCore.Qt.CheckState.Unchecked)

    def _checked_items(self) -> list[tuple[int, ModelFolder]]:
        picked: list[tuple[int, ModelFolder]] = []
        for r, mf in enumerate(self._folders):
            item = self.table.item(r, 0)
            if item is not None and item.checkState() == QtCore.Qt.CheckState.Checked:
                picked.append((r, mf))
        return picked

    def _checked_folders(self) -> list[ModelFolder]:
        return [mf for _, mf in self._checked_items()]

    def _update_details_panel(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if row < 0 or row >= len(self._folders):
            return
        mf = self._folders[row]
        lines = [
            f"Folder: {mf.folder_path}",
            f"Input chunks: {mf.parts_total} total, {mf.parts_unique} unique ({format_bytes(mf.total_input_bytes)})",
        ]
        if mf.duplicate_groups:
            lines.append(f"Duplicate groups: {len(mf.duplicate_groups)}")
            for g in mf.duplicate_groups[:5]:
                lines.append(f"  - {g[0].name} repeated {len(g)}x")
        if mf.png_files:
            lines.append("Textures: " + ", ".join(p.name for p in mf.png_files))
        if mf.combined_path and mf.combined_path.exists():
            lines.append(f"combined.obj: {format_bytes(mf.combined_bytes)}")
        if mf.watertight_path and mf.watertight_path.exists():
            lines.append(f"combined_watertight.obj: {format_bytes(mf.watertight_bytes)}")

        outcome = self._outcomes.get(mf.folder_path)
        wt_res = (outcome.watertight_result if outcome and outcome.watertight_result else None) or self._inspections.get(
            mf.folder_path
        )
        if outcome and outcome.merge_result:
            mr = outcome.merge_result
            lines.append(
                f"Merge stats: v={mr.v_count:,}, f={mr.f_count:,}, bad_idx={mr.bad_indices} ({mr.compression_note})"
            )
        if wt_res:
            st = wt_res.verified_stats
            lines.append(
                f"Watertight check ({wt_res.input_path.name}): "
                f"{'STRICTLY WATERTIGHT' if wt_res.strictly_watertight else 'NOT WATERTIGHT'}"
            )
            lines.append(
                f"  v={st.get('verts', 0):,} e={st.get('edges', 0):,} f={st.get('faces', 0):,} "
                f"islands={st.get('island_count', '?')}"
            )
            lines.append(
                f"  boundary_e={st.get('boundary_e', '?')} nonman_e={st.get('nonman_e', '?')} "
                f"nonman_v={st.get('nonman_v', '?')} non_contig={st.get('non_contig', '?')} "
                f"vol={st.get('volume', 0.0):.6f}"
            )
            if wt_res.dimensions:
                lines.append(f"  dimensions: {tuple(wt_res.dimensions)}")

        self.details_text.setPlainText("\n".join(lines))

    # ------------------------------------------------------------------ Context Menu

    def _show_table_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        mf = self._folders[row]
        menu = QtWidgets.QMenu(self)
        act_run = menu.addAction("Process This Model")
        act_inspect = menu.addAction("Inspect Watertightness (Blender)")
        act_clean = menu.addAction("Clean Up model_*.obj Here…")
        act_open = menu.addAction("Open Folder in File Manager")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_run:
            self._run_pipeline_on([(row, mf)])
        elif chosen == act_inspect:
            self._run_inspect_on([(row, mf)])
        elif chosen == act_clean:
            self.confirm_and_cleanup([mf])
        elif chosen == act_open:
            subprocess.Popen(["xdg-open", str(mf.folder_path)])

    # ------------------------------------------------------------------ Actions

    def start_scan(self) -> None:
        raw_path = self.path_edit.text().strip()
        if not raw_path:
            QtWidgets.QMessageBox.information(self, "Select Folder", "Choose or drop a folder first.")
            return
        root = Path(raw_path).expanduser()
        if not root.exists():
            QtWidgets.QMessageBox.warning(self, "Invalid Path", f"Path does not exist:\n{root}")
            return

        self._set_busy(True)
        self._outcomes.clear()
        self._inspections.clear()
        self._append_log(f"Scanning {root} (recursive={self.recursive_cb.isChecked()})...")

        worker = ScanWorker(root, recursive=self.recursive_cb.isChecked(), deduplicate=self.dedup_cb.isChecked())
        worker.log_message.connect(self._append_log)
        worker.scan_finished.connect(self._on_scan_finished)
        worker.scan_failed.connect(self._on_scan_failed)
        worker.finished.connect(self._cleanup_worker_ref)
        self._worker = worker
        worker.start()

    def _on_scan_finished(self, folders: list[ModelFolder]) -> None:
        self._folders = folders
        self._populate_table()
        self._append_log(f"Scan complete: {len(folders)} model folder(s) discovered.")
        self._set_busy(False)

    def _on_scan_failed(self, err: str) -> None:
        self._append_log(f"Scan failed: {err}")
        self._set_busy(False)
        QtWidgets.QMessageBox.critical(self, "Scan Error", err)

    def start_pipeline(self) -> None:
        items = self._checked_items()
        if not items:
            QtWidgets.QMessageBox.information(self, "Nothing Selected", "Check at least one model row.")
            return
        self._pending_cleanup_after_run = self.cleanup_after_cb.isChecked()
        self._run_pipeline_on(items)

    def _run_pipeline_on(self, items: list[tuple[int, ModelFolder]]) -> None:
        cfg = self._build_pipeline_config()
        if not cfg.do_combine and not cfg.do_watertight:
            QtWidgets.QMessageBox.information(
                self, "No Steps Selected", "Enable at least Combine or Watertight Repair."
            )
            return
        if cfg.do_watertight and find_blender_executable(cfg.watertight_options.blender_path) is None:
            QtWidgets.QMessageBox.warning(
                self,
                "Blender Not Found",
                "Watertight repair requires Blender. Install Blender or browse to its executable.",
            )
            return

        self._set_busy(True)
        self.progress_bar.setRange(0, len(items))
        self.progress_bar.setValue(0)

        worker = PipelineWorker(items, cfg)
        worker.log_message.connect(self._append_log)
        worker.progress_changed.connect(self._on_progress)
        worker.row_started.connect(lambda r: self._update_row_cells(r, self._folders[r], status="Processing…"))
        worker.row_finished.connect(self._on_pipeline_row_finished)
        worker.batch_finished.connect(self._on_pipeline_finished)
        worker.finished.connect(self._cleanup_worker_ref)
        self._worker = worker
        worker.start()

    def _on_progress(self, cur: int, total: int) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(cur)

    def _on_pipeline_row_finished(self, row: int, outcome: ModelRunOutcome) -> None:
        mf = self._folders[row]
        self._outcomes[mf.folder_path] = outcome
        if outcome.error:
            status = f"ERROR: {outcome.error[:40]}"
        elif outcome.watertight_result:
            wt = outcome.watertight_result
            status = "Done · WATERTIGHT ✓" if wt.strictly_watertight else "Done · NOT WATERTIGHT"
        else:
            status = "Done"
        self._update_row_cells(row, mf, status=status)
        self._update_details_panel()

    def _on_pipeline_finished(self, cancelled: bool) -> None:
        self._set_busy(False)
        self._append_log("Pipeline cancelled." if cancelled else "Pipeline finished.")
        if self._pending_cleanup_after_run and not cancelled:
            self._pending_cleanup_after_run = False
            self.confirm_and_cleanup(self._checked_folders())
        self._pending_cleanup_after_run = False

    def start_inspect(self) -> None:
        items = self._checked_items()
        if not items:
            QtWidgets.QMessageBox.information(self, "Nothing Selected", "Check at least one model row.")
            return
        self._run_inspect_on(items)

    def _run_inspect_on(self, items: list[tuple[int, ModelFolder]]) -> None:
        cfg = self._build_pipeline_config()
        if find_blender_executable(cfg.watertight_options.blender_path) is None:
            QtWidgets.QMessageBox.warning(self, "Blender Not Found", "Inspect requires Blender.")
            return

        self._set_busy(True)
        self.progress_bar.setRange(0, len(items))
        self.progress_bar.setValue(0)

        worker = InspectWorker(items, cfg.watertight_options)
        worker.log_message.connect(self._append_log)
        worker.progress_changed.connect(self._on_progress)
        worker.row_started.connect(lambda r: self._update_row_cells(r, self._folders[r], status="Inspecting…"))
        worker.row_finished.connect(self._on_inspect_row_finished)
        worker.batch_finished.connect(lambda cancelled: (self._set_busy(False), self._append_log("Inspect finished.")))
        worker.finished.connect(self._cleanup_worker_ref)
        self._worker = worker
        worker.start()

    def _on_inspect_row_finished(self, row: int, res: WatertightResult | None, err: str) -> None:
        mf = self._folders[row]
        if res is not None:
            self._inspections[mf.folder_path] = res
            status = "WATERTIGHT ✓" if res.strictly_watertight else f"NOT WATERTIGHT (be={res.verified_stats.get('boundary_e', '?')})"
        else:
            status = f"Inspect skipped: {err[:36]}"
        self._update_row_cells(row, mf, status=status)
        self._update_details_panel()

    def confirm_and_cleanup(self, folders: list[ModelFolder]) -> None:
        if not folders:
            QtWidgets.QMessageBox.information(self, "Nothing Selected", "Check at least one model row.")
            return
        plan = preview_cleanup(folders, require_combined=True)
        if plan.planned_files == 0:
            msg = "No eligible old model_*.obj files found to delete."
            if plan.skipped_folders:
                msg += f"\n({len(plan.skipped_folders)} folder(s) skipped because combined.obj does not exist yet.)"
            QtWidgets.QMessageBox.information(self, "Nothing to Clean Up", msg)
            return

        lines = [
            f"Delete {plan.planned_files} old model_*.obj file(s) and free {format_bytes(plan.planned_bytes)}?",
            "",
            "Only model_<number>.obj files inside folders that already have a verified non-empty combined.obj will be removed.",
            "combined.obj, combined_watertight.obj, combined.mtl, .png textures, and .stl files are NEVER touched.",
            "",
        ]
        for p in plan.plans[:10]:
            if p.skipped_reason:
                lines.append(f"SKIP {p.rel_name}: {p.skipped_reason}")
            else:
                lines.append(f"• {p.rel_name}: {len(p.files_to_delete)} file(s) ({format_bytes(p.bytes_to_free)})")
        if len(plan.plans) > 10:
            lines.append(f"…and {len(plan.plans) - 10} more folder(s).")

        reply = QtWidgets.QMessageBox.question(
            self,
            "Confirm Cleanup",
            "\n".join(lines),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True)
        worker = CleanupWorker(folders)
        worker.log_message.connect(self._append_log)
        worker.cleanup_finished.connect(self._on_cleanup_finished)
        worker.finished.connect(self._cleanup_worker_ref)
        self._worker = worker
        worker.start()

    def _on_cleanup_finished(self, res: object) -> None:
        self._append_log(
            f"Cleanup complete: removed {res.deleted_files} files ({format_bytes(res.freed_bytes)} freed)."
        )
        self._set_busy(False)
        self.start_scan()

    def _cleanup_worker_ref(self) -> None:
        self._worker = None


def launch_gui(initial_path: Path | None = None) -> int:
    """Start the PySide6 desktop application."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Mesh Uniter")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)

    win = MainWindow(initial_path=initial_path)
    win.show()
    return app.exec()
