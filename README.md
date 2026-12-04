# Mesh Uniter

> **AI-Generated Project:** This application was created with AI assistance.

Desktop GUI (PySide6) and CLI tool for turning split or duplicated `.obj` exports (such as multi-part `model_*.obj` archives) into clean, compact, verified-watertight 3D models.

## Features
- **Single-Folder & Batch Discovery**: Drag & drop a single model folder or a parent folder containing multiple models.
- **Chunk Deduplication**: MD5 geometry hashing detects repeated `model_*.obj` copies (skipping `mtllib` and `o` header lines) so identical parts are merged only once.
- **Lossless OBJ Merging**: Offsets positive and negative `v`, `vt`, and `vn` face indices and validates zero out-of-range indices.
- **Float Precision Compression**: Trims noisy high-precision floats (`v`/`vt` to 6 decimals, `vn` to 4 decimals by default) and supports an optional MiB size cap (e.g., keeping outputs under 100 MiB). Can also compress an existing `combined.obj` in-place.
- **Auto Material Linking**: Generates `combined.mtl` referencing the texture when a single `.png` texture is present in the folder.
- **Watertight Repair & Verification (Blender)**: Runs Blender headless to weld seams (`remove_doubles`), iteratively clean fin faces, non-manifold edges, and bowtie vertices, cap holes, drop tiny stray shards, recalculate outward normals, export `combined_watertight.obj` (and optionally `.stl`), and re-import the output to verify strict watertightness.
- **Safe Split-Chunk Cleanup**: Previews exact file count and disk space to be freed, and only deletes `model_<number>.obj` files inside folders that already contain a non-empty `combined.obj`.

## Requirements
- **Python 3.10+**
- **PySide6** (for the desktop GUI; CLI mode uses the Python standard library only)
- **Blender** (optional, required for watertight inspection and repair; tested with Blender 5.3)

## Usage

### Clone & Launch GUI
```bash
git clone https://github.com/CatWar2/mesh-uniter.git
cd mesh-uniter
python3 main.py
```

Or pre-load a folder directly:
```bash
./run.sh "/path/to/models"
```

### Headless CLI Mode
```bash
# Combine, deduplicate, compress, repair watertight, export STL, and clean up model_*.obj
python3 main.py --cli "/path/to/folder" --watertight --stl --cleanup --yes

# Read-only watertightness inspection
python3 main.py --cli "/path/to/folder" --inspect
```

Run `python3 main.py --help` to see all CLI options.

## Tests
```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```
