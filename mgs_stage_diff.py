#!/usr/bin/env python3
"""
MGS1 STAGE.DIR Binary Diff Diagnostic Tool
Compares two STAGE.DIR files and reports exactly where they differ,
with context about which stage/file the differences fall within.

Usage:
  python3 mgs_stage_diff.py <original_STAGE.DIR> <recompiled_STAGE.DIR> [manifest_dir]

  original_STAGE.DIR   - The original file
  recompiled_STAGE.DIR - The recompiled file to compare against
  manifest_dir         - (Optional) Directory with extracted manifests for
                         context-aware diff (stage names, file boundaries)

Output:
  - Summary of size differences
  - List of differing byte ranges with file positions
  - Context: which stage and file each difference falls within
  - Hex dump of first N differences for inspection
"""

import sys
import os
import struct
import json
from pathlib import Path

SECTOR_SIZE = 0x800
MAX_DIFF_REGIONS_DETAIL = 50  # Max number of diff regions to show in detail
HEX_CONTEXT_BYTES = 32       # Bytes of hex context around each diff


def load_offset_map(manifest_dir: str) -> list:
    """
    Load the master manifest and build an offset map for context.
    Returns a sorted list of (offset, end_offset, description) tuples.
    """
    regions = []
    manifest_path = Path(manifest_dir) / "_master_manifest.json"

    if not manifest_path.exists():
        return regions

    with open(manifest_path) as f:
        master = json.load(f)

    # Master TOC region
    first_data = master.get("first_data_offset", SECTOR_SIZE)
    regions.append((0, first_data, "Master TOC"))

    # Stage regions
    for stage in master.get("stages", []):
        offset = stage["offset"]
        size = stage["size"]
        name = stage["stage_name"]
        regions.append((offset, offset + size, f"Stage: {name}"))

        # Try to load per-stage manifest for file-level detail
        stage_manifest_path = (Path(manifest_dir) / name / "_manifest.json")
        if stage_manifest_path.exists():
            with open(stage_manifest_path) as f:
                sm = json.load(f)
            for finfo in sm.get("files", []):
                if finfo.get("filename") and finfo.get("size", 0) > 0:
                    fo = offset + finfo["offset"]
                    fs = finfo["size"]
                    regions.append(
                        (fo, fo + fs, f"  File: {name}/{finfo['filename']}")
                    )

    regions.sort(key=lambda x: x[0])
    return regions


def find_region(offset: int, regions: list) -> str:
    """Find the most specific region containing the given offset."""
    best = None
    for start, end, desc in regions:
        if start <= offset < end:
            best = desc  # Later (more specific) matches override
    return best or "Unknown"


def hex_dump(data: bytes, offset: int, length: int = 16, prefix: str = "") -> str:
    """Produce a hex dump string for a slice of data."""
    lines = []
    for i in range(0, min(length, len(data) - offset), 16):
        addr = offset + i
        chunk = data[addr:addr + 16]
        hex_str = " ".join(f"{b:02X}" for b in chunk)
        ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{prefix}  0x{addr:08X}: {hex_str:<48s} |{ascii_str}|")
    return "\n".join(lines)


def find_diff_regions(data1: bytes, data2: bytes) -> list:
    """
    Find contiguous regions where data1 and data2 differ.
    Returns list of (start_offset, length) tuples.
    """
    min_len = min(len(data1), len(data2))
    regions = []
    in_diff = False
    diff_start = 0

    for i in range(min_len):
        if data1[i] != data2[i]:
            if not in_diff:
                diff_start = i
                in_diff = True
        else:
            if in_diff:
                regions.append((diff_start, i - diff_start))
                in_diff = False

    if in_diff:
        regions.append((diff_start, min_len - diff_start))

    # If sizes differ, add the tail
    if len(data1) != len(data2):
        tail_start = min_len
        tail_len = abs(len(data1) - len(data2))
        regions.append((tail_start, tail_len))

    return regions


def diff_files(path1: str, path2: str, manifest_dir: str = None):
    """Compare two STAGE.DIR files and report differences."""
    with open(path1, "rb") as f:
        data1 = f.read()
    with open(path2, "rb") as f:
        data2 = f.read()

    size1 = len(data1)
    size2 = len(data2)

    print(f"{'=' * 70}")
    print(f"MGS STAGE.DIR Binary Diff")
    print(f"{'=' * 70}")
    print(f"File A (original):    {path1}")
    print(f"  Size: {size1} bytes ({size1 // SECTOR_SIZE} sectors)")
    print(f"File B (recompiled):  {path2}")
    print(f"  Size: {size2} bytes ({size2 // SECTOR_SIZE} sectors)")
    print(f"  Size difference: {size2 - size1:+d} bytes")
    print()

    # Load region map for context
    regions = []
    if manifest_dir:
        regions = load_offset_map(manifest_dir)
        if regions:
            print(f"Loaded {len(regions)} regions from manifests for context")
            print()

    # Compare headers
    if size1 >= 4 and size2 >= 4:
        h1_w0 = struct.unpack_from("<H", data1, 0)[0]
        h1_w1 = struct.unpack_from("<H", data1, 2)[0]
        h2_w0 = struct.unpack_from("<H", data2, 0)[0]
        h2_w1 = struct.unpack_from("<H", data2, 2)[0]

        print("Master Header Comparison:")
        print(f"  Word 0 (flags):   A=0x{h1_w0:04X}  B=0x{h2_w0:04X}  "
              f"{'✓ Match' if h1_w0 == h2_w0 else '✗ DIFFER'}")
        print(f"  Word 1 (sectors): A=0x{h1_w1:04X} ({h1_w1})  "
              f"B=0x{h2_w1:04X} ({h2_w1})  "
              f"{'✓ Match' if h1_w1 == h2_w1 else '✗ DIFFER'}")
        print()

    # Find all diff regions
    diff_regions = find_diff_regions(data1, data2)

    if not diff_regions:
        print("✓ Files are IDENTICAL (byte-for-byte match)")
        return True

    # Count total differing bytes
    total_diff_bytes = sum(length for _, length in diff_regions)
    min_len = min(size1, size2)

    print(f"Differences found:")
    print(f"  Differing regions: {len(diff_regions)}")
    print(f"  Total differing bytes: {total_diff_bytes}")
    print(f"  Overlap region: {min_len} bytes")
    if min_len > 0:
        print(f"  Diff percentage: {total_diff_bytes / min_len * 100:.4f}%")
    print()

    # Categorize diffs by region
    if regions:
        region_diffs = {}
        for start, length in diff_regions:
            region_name = find_region(start, regions)
            if region_name not in region_diffs:
                region_diffs[region_name] = {"count": 0, "bytes": 0}
            region_diffs[region_name]["count"] += 1
            region_diffs[region_name]["bytes"] += length

        print("Differences by Region:")
        print(f"  {'Region':<50s} {'Regions':>8s} {'Bytes':>10s}")
        print(f"  {'-'*50} {'-'*8} {'-'*10}")
        for region_name, info in sorted(region_diffs.items()):
            print(f"  {region_name:<50s} {info['count']:>8d} {info['bytes']:>10d}")
        print()

    # Detailed diff listing
    print(f"Detailed Differences (first {MAX_DIFF_REGIONS_DETAIL}):")
    print(f"{'─' * 70}")

    for idx, (start, length) in enumerate(diff_regions[:MAX_DIFF_REGIONS_DETAIL]):
        sector = start // SECTOR_SIZE
        sector_offset = start % SECTOR_SIZE
        context = find_region(start, regions) if regions else ""

        print(f"\nDiff #{idx + 1}: offset 0x{start:08X} "
              f"(sector {sector}, +0x{sector_offset:03X}), "
              f"{length} byte(s)")
        if context:
            print(f"  Context: {context}")

        # Show hex dump of differing bytes (limited)
        show_bytes = min(length, HEX_CONTEXT_BYTES)
        if start < size1:
            print(f"  File A:")
            print(hex_dump(data1, start, show_bytes, "    "))
        if start < size2:
            print(f"  File B:")
            print(hex_dump(data2, start, show_bytes, "    "))

        if length > HEX_CONTEXT_BYTES:
            print(f"  ... ({length - HEX_CONTEXT_BYTES} more differing bytes)")

    if len(diff_regions) > MAX_DIFF_REGIONS_DETAIL:
        remaining = len(diff_regions) - MAX_DIFF_REGIONS_DETAIL
        remaining_bytes = sum(l for _, l in diff_regions[MAX_DIFF_REGIONS_DETAIL:])
        print(f"\n... and {remaining} more diff regions "
              f"({remaining_bytes} additional bytes)")

    # Size tail analysis
    if size1 != size2:
        print(f"\n{'─' * 70}")
        print(f"Size Difference Analysis:")
        if size1 > size2:
            print(f"  File A is {size1 - size2} bytes LONGER than File B")
            print(f"  Tail starts at offset 0x{size2:08X}")
            tail = data1[size2:min(size2 + 64, size1)]
            if tail == b'\x00' * len(tail):
                print(f"  Tail content: all zeros (padding)")
            else:
                print(f"  Tail content (first 64 bytes):")
                print(hex_dump(data1, size2, min(64, size1 - size2), "    "))
        else:
            print(f"  File B is {size2 - size1} bytes LONGER than File A")
            print(f"  Tail starts at offset 0x{size1:08X}")
            tail = data2[size1:min(size1 + 64, size2)]
            if tail == b'\x00' * len(tail):
                print(f"  Tail content: all zeros (padding)")
            else:
                print(f"  Tail content (first 64 bytes):")
                print(hex_dump(data2, size1, min(64, size2 - size1), "    "))

    print(f"\n{'=' * 70}")
    print(f"Summary: {len(diff_regions)} diff regions, "
          f"{total_diff_bytes} bytes differ")
    print(f"{'=' * 70}")

    return False


def main():
    if len(sys.argv) < 3:
        print(f"Usage: {sys.argv[0]} <original> <recompiled> [manifest_dir]")
        print(f"  original     - Original STAGE.DIR file")
        print(f"  recompiled   - Recompiled STAGE.DIR to compare")
        print(f"  manifest_dir - (Optional) Extracted directory with manifests")
        print(f"                 for context-aware diff output")
        sys.exit(1)

    path1 = sys.argv[1]
    path2 = sys.argv[2]
    manifest_dir = sys.argv[3] if len(sys.argv) > 3 else None

    for p in [path1, path2]:
        if not os.path.isfile(p):
            print(f"ERROR: File not found: {p}")
            sys.exit(1)

    if manifest_dir and not os.path.isdir(manifest_dir):
        print(f"WARNING: Manifest directory not found: {manifest_dir}")
        manifest_dir = None

    match = diff_files(path1, path2, manifest_dir)
    sys.exit(0 if match else 1)


if __name__ == "__main__":
    main()
