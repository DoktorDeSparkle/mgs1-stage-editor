#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Recompiler (Fixed for block-based TOC format)
Rebuilds a STAGE.DIR archive from previously extracted files.

This version handles the format where the master TOC contains:
  - Stage name (8 bytes ASCII, null-padded/terminated)
  - Start block number (4 bytes uint32 LE), where block size = 0x800

Usage:
  python3 mgs_stage_recompile.py <input_directory> [output_STAGE.DIR] [--raw]
"""

import sys
import os
import struct
import json
from pathlib import Path

SECTOR_SIZE = 0x800


def align_up(value: int, alignment: int) -> int:
    """Align value up to the given boundary."""
    return (value + alignment - 1) & ~(alignment - 1)


def pad_to_alignment(data: bytearray, alignment: int):
    """Pad data with zeros to reach the next alignment boundary."""
    current = len(data)
    aligned = align_up(current, alignment)
    if aligned > current:
        data.extend(b'\x00' * (aligned - current))


def build_stage_from_manifest(stage_dir: Path, manifest: dict) -> bytes:
    """Rebuild a single stage binary from its manifest and extracted files.

    Reproduces the layout documented in mgs_stage_extract.extract_stage_files:
    normal files listed before the c-family terminator, then the packed
    c-family region, then the normal files listed after the terminator.
    """
    files_info = manifest.get("files", [])
    toc_raw = manifest.get("toc_raw", [])

    # Load every file's real bytes up front.
    file_datas = []
    for finfo in files_info:
        fname = finfo.get("filename")
        if fname is None:
            file_datas.append(b'')
            continue
        fpath = stage_dir / fname
        if fpath.exists():
            file_datas.append(fpath.read_bytes())
        else:
            print(f"    WARNING: Missing file {fname}, using zeros")
            file_datas.append(b'\x00' * finfo["size"])

    entry_count = manifest.get("entry_count", len(toc_raw))
    toc_total = 4 + (entry_count + 1) * 8  # +1 for the 8-byte zero terminator
    data_start = align_up(toc_total, SECTOR_SIZE)

    pre_normal = [i for i, f in enumerate(files_info)
                  if not f.get("is_c_family") and not f.get("post_c_family")]
    c_family = [i for i, f in enumerate(files_info) if f.get("is_c_family")]
    post_normal = [i for i, f in enumerate(files_info)
                   if not f.get("is_c_family") and f.get("post_c_family")]

    data_region = bytearray()
    normal_sizes = {}        # file index -> size written to the TOC
    c_relative_offsets = []  # in c-family TOC order
    c_total_size = 0

    def place_normal(fi):
        fdata = file_datas[fi]
        normal_sizes[fi] = len(fdata)
        data_region.extend(fdata)
        pad_to_alignment(data_region, SECTOR_SIZE)

    # 1. Normal files ahead of the packed region
    for fi in pre_normal:
        place_normal(fi)

    # 2. Packed c-family region (starts on a sector boundary, members 4-aligned)
    if c_family:
        c_base = len(data_region)
        for fi in c_family:
            c_relative_offsets.append(len(data_region) - c_base)
            data_region.extend(file_datas[fi])
            pad_to_alignment(data_region, 4)
        c_total_size = len(data_region) - c_base
        pad_to_alignment(data_region, SECTOR_SIZE)

    # 3. Normal files that follow the packed region
    for fi in post_normal:
        place_normal(fi)

    # Rebuild the TOC.
    toc = bytearray()
    header_w0 = manifest.get("header_word0", 0)
    total_sectors = align_up(data_start + len(data_region), SECTOR_SIZE) // SECTOR_SIZE

    toc.extend(struct.pack("<H", header_w0))
    toc.extend(struct.pack("<H", total_sectors))

    normal_order = pre_normal + post_normal
    normal_pos = 0
    c_idx = 0

    if toc_raw:
        for raw_hex in toc_raw:
            raw_bytes = bytes.fromhex(raw_hex)
            file_id = struct.unpack_from("<H", raw_bytes, 0)[0]
            family = raw_bytes[2]
            type_byte = raw_bytes[3]
            orig_value = struct.unpack_from("<I", raw_bytes, 4)[0]

            is_c_term = (family == 0x63 and type_byte == 0xFF)
            is_c_fam = (family == 0x63 and not is_c_term)

            if is_c_term:
                value = c_total_size
            elif is_c_fam:
                value = (c_relative_offsets[c_idx]
                         if c_idx < len(c_relative_offsets) else orig_value)
                c_idx += 1
            else:
                if normal_pos < len(normal_order):
                    value = normal_sizes.get(normal_order[normal_pos], orig_value)
                else:
                    value = orig_value
                normal_pos += 1

            toc.extend(struct.pack("<H", file_id))
            toc.append(family)
            toc.append(type_byte)
            toc.extend(struct.pack("<I", value))
    else:
        # No raw TOC preserved - rebuild entries from files_info order.
        for fi, finfo in enumerate(files_info):
            toc.extend(struct.pack("<H", finfo["file_id"]))
            toc.append(finfo["family"])
            toc.append(finfo["type"])
            if finfo.get("is_c_family"):
                value = (c_relative_offsets[c_idx]
                         if c_idx < len(c_relative_offsets) else finfo["size"])
                c_idx += 1
            else:
                value = normal_sizes.get(fi, finfo["size"])
            toc.extend(struct.pack("<I", value))

    toc.extend(b'\x00' * 8)  # zero terminator
    pad_to_alignment(toc, SECTOR_SIZE)

    result = bytearray(toc)
    result.extend(data_region)
    pad_to_alignment(result, SECTOR_SIZE)

    return bytes(result)


def build_stage_from_raw(stage_dir: Path) -> bytes:
    """Use the raw stage blob directly."""
    raw_path = stage_dir / "_raw_stage.bin"
    if raw_path.exists():
        data = raw_path.read_bytes()
        # Ensure sector alignment
        aligned_size = align_up(len(data), SECTOR_SIZE)
        if aligned_size > len(data):
            data = data + b'\x00' * (aligned_size - len(data))
        return data
    return b''


def recompile_stage_dir(input_dir: str, output_path: str = "./STAGE.DIR",
                        use_raw: bool = False):
    """Recompile a STAGE.DIR from extracted directory structure."""
    input_path = Path(input_dir)
    master_manifest_path = input_path / "_master_manifest.json"

    if not master_manifest_path.exists():
        print(f"ERROR: Master manifest not found: {master_manifest_path}")
        print("  Run mgs_stage_extract.py first to produce the manifests.")
        sys.exit(1)

    with open(master_manifest_path) as f:
        master = json.load(f)

    stages = master["stages"]
    print(f"Recompiling STAGE.DIR with {len(stages)} stages")
    print(f"Mode: {'RAW (using _raw_stage.bin blobs)' if use_raw else 'MANIFEST (from individual files)'}")

    # Step 1: Build all stage blobs
    stage_blobs = []
    for stage_info in stages:
        stage_name = stage_info["stage_name"]
        stage_index = stage_info["stage_index"]
        stage_dir = input_path / f"stage_{stage_index:03d}_{stage_name}"
        print(f"  Building stage: {stage_name:8s}...", end=" ")

        if use_raw:
            blob = build_stage_from_raw(stage_dir)
        else:
            stage_manifest_path = stage_dir / "_manifest.json"
            if stage_manifest_path.exists():
                with open(stage_manifest_path) as f:
                    stage_manifest = json.load(f)
                blob = build_stage_from_manifest(stage_dir, stage_manifest)
            else:
                print("(no manifest, using raw)")
                blob = build_stage_from_raw(stage_dir)

        stage_blobs.append(blob)
        print(f"{len(blob)} bytes")

    # Step 2: Build master TOC (12-byte entries: name + padding + block)
    master_toc = bytearray()

    # Master header (4 bytes)
    master_header = master.get("master_header", 0x00000480)
    master_toc.extend(struct.pack("<I", master_header))

    # Calculate block numbers for each stage
    current_block = 1  # First stage starts at block 1 (offset 0x800)

    # Master TOC entries (12 bytes each: 8-byte name + 4-byte block)
    for idx, stage_info in enumerate(stages):
        blob_size = len(stage_blobs[idx])
        stage_name = stage_info["stage_name"]

        # Encode stage name (up to 8 bytes, null-padded)
        name_bytes = stage_name.encode('ascii')[:8].ljust(8, b'\x00')

        # Write entry: name (8 bytes) + block (4 bytes)
        master_toc.extend(name_bytes)
        master_toc.extend(struct.pack("<I", current_block))

        # Calculate next block position
        stage_sectors = blob_size // SECTOR_SIZE
        current_block += stage_sectors

    # Pad master TOC to sector boundary
    pad_to_alignment(master_toc, SECTOR_SIZE)

    # Step 3: Assemble final file
    output = bytearray(master_toc)

    for blob in stage_blobs:
        output.extend(blob)
        # Each stage already sector-aligned by build functions

    # Write output
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_bytes(output)

    total_sectors = len(output) // SECTOR_SIZE

    print(f"\n{'=' * 60}")
    print(f"Recompilation complete!")
    print(f"  Output: {output_file.resolve()}")
    print(f"  Size: {len(output)} bytes ({total_sectors} sectors)")
    print(f"  Original size: {master.get('source_size', 'unknown')} bytes")
    if master.get('source_size'):
        diff = len(output) - master['source_size']
        if diff == 0:
            print(f"  Size match: EXACT ✓")
        else:
            print(f"  Size difference: {diff:+d} bytes")
    print(f"{'=' * 60}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <input_directory> [output_STAGE.DIR] [--raw]")
        print(f"  input_directory  - Directory with extracted stages + manifests")
        print(f"  output_STAGE.DIR - Output file path (default: ./STAGE.DIR)")
        print(f"  --raw            - Use raw stage blobs instead of individual files")
        sys.exit(1)

    input_dir = sys.argv[1]
    output_path = "./STAGE_recompiled.DIR"
    use_raw = False

    args = sys.argv[2:]
    for arg in args:
        if arg == "--raw":
            use_raw = True
        else:
            output_path = arg

    if not os.path.isdir(input_dir):
        print(f"ERROR: Directory not found: {input_dir}")
        sys.exit(1)

    recompile_stage_dir(input_dir, output_path, use_raw)


if __name__ == "__main__":
    main()
