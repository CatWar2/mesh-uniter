"""Tests for OBJ merging, index offsetting, precision compression, and MTL generation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mesh_uniter.core.obj_ops import MergeOptions, compress_obj_file, format_float, merge_obj_parts


class ObjOpsTests(unittest.TestCase):
    def test_format_float(self) -> None:
        self.assertEqual(format_float("-0.00000001", 6), "0")
        self.assertEqual(format_float("1.5000000", 6), "1.5")
        self.assertEqual(format_float("2.123456789", 4), "2.1235")

    def test_merge_offsets_mixed_and_negative_indices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            p0 = d / "model_0.obj"
            p1 = d / "model_1.obj"
            tex = d / "texture.png"
            tex.write_bytes(b"fake")

            p0.write_text(
                "mtllib x.mtl\no part0\n"
                "v 0.123456789 -0.00000001 1.0000000\n"
                "v 1 0 0\n"
                "v 0 1 0\n"
                "vt 0.5 0.5\n"
                "vt 1.0 0.0\n"
                "vt 0.0 1.0\n"
                "vn 0.0 0.0 1.0\n"
                "f 1/1/1 2/2/1 3/3/1\n",
                encoding="utf-8",
            )
            # Chunk 2 uses negative indices, v//vn, and v/vt formats
            p1.write_text(
                "v 0 0 1\n"
                "v 1 0 1\n"
                "v 0 1 1\n"
                "vt 0.25 0.25\n"
                "vn 0 1 0\n"
                "f -3/-1/-1 -2//1 -1/1\n",
                encoding="utf-8",
            )

            out_obj = d / "combined.obj"
            res = merge_obj_parts(
                [p0, p1],
                out_obj,
                options=MergeOptions(trim_precision=True, v_decimals=6, vt_decimals=6, vn_decimals=4),
                png_files=[tex],
                object_name="My Sculpture (1)",
            )
            self.assertEqual(res.bad_indices, 0)
            self.assertEqual(res.v_count, 6)
            self.assertEqual(res.vt_count, 4)
            self.assertEqual(res.vn_count, 2)
            self.assertEqual(res.f_count, 2)
            self.assertIsNotNone(res.mtl_path)
            self.assertTrue((d / "combined.mtl").is_file())
            self.assertIn("map_Kd texture.png", (d / "combined.mtl").read_text(encoding="utf-8"))

            text = out_obj.read_text(encoding="utf-8")
            self.assertIn("mtllib combined.mtl\n", text)
            self.assertIn("o My_Sculpture_1\n", text)
            self.assertIn("v 0.123457 0 1\n", text)
            self.assertIn("f 1/1/1 2/2/1 3/3/1\n", text)
            self.assertIn("f 4/4/2 5//2 6/4\n", text)

    def test_compress_existing_obj_and_strip_normals_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            p = d / "combined.obj"
            lines = ["o big\n"]
            for i in range(500):
                lines.append(f"v {i}.123456789012345 {i}.987654321098765 0.000000000000001\n")
                lines.append("vt 0.123456789012345 0.987654321098765\n")
                lines.append("vn 0.123456789012345 0.234567890123456 0.9640123456789\n")
            for i in range(1, 498):
                lines.append(f"f {i}/{i}/{i} {i+1}/{i+1}/{i+1} {i+2}/{i+2}/{i+2}\n")
            p.write_text("".join(lines), encoding="utf-8")

            before = p.stat().st_size
            # Force tiny target so step-down + normal stripping triggers
            res = compress_obj_file(
                p,
                target_max_mb=0.02,
                allow_strip_normals=True,
            )
            self.assertLess(res.after_bytes, before)
            self.assertEqual(res.vn_count, 0)
            content = p.read_text(encoding="utf-8")
            self.assertNotIn("\nvn ", content)
            self.assertIn("f 1/1 2/2 3/3\n", content)


if __name__ == "__main__":
    unittest.main()
