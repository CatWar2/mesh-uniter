"""Tests for safe model_*.obj cleanup."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mesh_uniter.core.cleanup import preview_cleanup, run_cleanup
from mesh_uniter.core.scanner import scan_models


class CleanupTests(unittest.TestCase):
    def test_cleanup_skips_missing_combined_and_keeps_non_chunk_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            ready = root / "Ready"
            ready.mkdir()
            (ready / "model_0.obj").write_text("v 0 0 0\n", encoding="utf-8")
            (ready / "model_12.obj").write_text("v 1 0 0\n", encoding="utf-8")
            (ready / "combined.obj").write_text("v 0 0 0\n", encoding="utf-8")
            (ready / "combined_watertight.obj").write_text("v 0 0 0\n", encoding="utf-8")
            (ready / "combined.mtl").write_text("newmtl m\n", encoding="utf-8")
            (ready / "tex.png").write_bytes(b"png")
            (ready / "custom_keep.obj").write_text("v 0 0 0\n", encoding="utf-8")

            missing = root / "NotCombinedYet"
            missing.mkdir()
            (missing / "model_0.obj").write_text("v 0 0 0\n", encoding="utf-8")

            folders = scan_models(root, recursive=True, deduplicate=False)
            plan = preview_cleanup(folders, require_combined=True)
            self.assertEqual(plan.planned_files, 2)
            self.assertEqual(len(plan.skipped_folders), 1)

            res = run_cleanup(folders, require_combined=True)
            self.assertEqual(res.deleted_files, 2)
            self.assertFalse((ready / "model_0.obj").exists())
            self.assertFalse((ready / "model_12.obj").exists())
            self.assertTrue((ready / "combined.obj").exists())
            self.assertTrue((ready / "combined_watertight.obj").exists())
            self.assertTrue((ready / "combined.mtl").exists())
            self.assertTrue((ready / "tex.png").exists())
            self.assertTrue((ready / "custom_keep.obj").exists())
            # Uncombined folder must remain untouched
            self.assertTrue((missing / "model_0.obj").exists())


if __name__ == "__main__":
    unittest.main()
