"""Tests for model folder discovery and geometry deduplication."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mesh_uniter.core.scanner import natural_sort_key, scan_models


class ScannerTests(unittest.TestCase):
    def test_natural_sort_key(self) -> None:
        names = ["model_10.obj", "model_2.obj", "model_0.obj", "model_1.obj"]
        ordered = sorted(names, key=natural_sort_key)
        self.assertEqual(ordered, ["model_0.obj", "model_1.obj", "model_2.obj", "model_10.obj"])

    def test_deduplication_ignores_header_and_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "ModelA"
            a.mkdir()
            geom_a = "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
            (a / "model_0.obj").write_text(f"mtllib m0.mtl\no m0\n{geom_a}", encoding="utf-8")
            (a / "model_1.obj").write_text(
                f"mtllib m1.mtl\r\no m1\r\n" + geom_a.replace("\n", "\r\n"),
                encoding="utf-8",
            )
            (a / "model_2.obj").write_text(
                "mtllib m2.mtl\no m2\nv 0 0 1\nv 1 0 1\nv 0 1 1\nf 1 2 3\n",
                encoding="utf-8",
            )
            (a / "tex.png").write_bytes(b"png")

            b = root / "ModelB"
            b.mkdir()
            (b / "combined.obj").write_text(geom_a, encoding="utf-8")

            folders = scan_models(root, recursive=True, deduplicate=True)
            self.assertEqual(len(folders), 2)

            by_name = {f.rel_name: f for f in folders}
            fa = by_name["ModelA"]
            self.assertEqual(fa.parts_total, 3)
            self.assertEqual(fa.parts_unique, 2)
            self.assertEqual([p.name for p in fa.unique_files], ["model_0.obj", "model_2.obj"])
            self.assertEqual(len(fa.duplicate_groups), 1)
            self.assertEqual(len(fa.png_files), 1)

            fb = by_name["ModelB"]
            self.assertEqual(fb.parts_total, 0)
            self.assertIsNotNone(fb.combined_path)
            self.assertEqual(fb.primary_watertight_source, fb.combined_path)


if __name__ == "__main__":
    unittest.main()
