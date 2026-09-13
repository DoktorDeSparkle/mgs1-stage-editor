#!/usr/bin/env python3
"""
MGS1 STAGE.DIR Demo Offset Reference Scanner

Scans a STAGE.DIR archive for DEMO (cutscene) references and reports which
DEMO offsets are referenced by each stage. Useful for cataloguing demo
prevalence and per-stage usage.

Demo reference pattern (12 bytes):
  [50 73 06 0A] [demo_offset: 4 bytes] [50 70 04 08]

The 4 bytes between the two marker patterns are the demo offset pointing
into the DEMO data.

Only the GCL-bearing regions of the archive (.bin stage overlays and .gcx
scripts, ~14% of the file) are scanned; see mgs_stage_index.  Pass --full to
sweep every byte, which is ~7x slower and turns up false positives in texture
and audio data.

Usage:
  python3 mgs_stage_demos.py <STAGE.DIR> [--json output.json]
"""

import os
import sys
import struct
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mgs_stage_index import build_index, iter_regions, CODE_EXTENSIONS

SECTOR_SIZE = 0x800

PATTERN_A = bytes.fromhex("5073060a")
PATTERN_B = bytes.fromhex("50700408")


def parse_master_toc(data: bytes):
    """Parse the master TOC and return list of (name, start, end) tuples."""
    list_size = struct.unpack_from('<I', data, 0)[0]
    num_entries = list_size // 12

    entries = []
    for i in range(num_entries):
        base = 4 + i * 12
        name = data[base:base + 8].rstrip(b'\x00').decode('ascii', errors='replace')
        block = struct.unpack_from('<I', data, base + 8)[0]
        entries.append((name, block * SECTOR_SIZE))

    toc = []
    for i, (name, start) in enumerate(entries):
        end = entries[i + 1][1] if i + 1 < len(entries) else len(data)
        toc.append((name, start, end))

    return toc


def scan_ranges(data: bytes, full: bool):
    """Return {stage_name: [(start, end), ...]} for the regions worth scanning."""
    if full:
        return {name: [(start, end)] for name, start, end in parse_master_toc(data)}

    ranges = {}
    for region in iter_regions(build_index(data), CODE_EXTENSIONS):
        ranges.setdefault(region.stage_name, []).append((region.start, region.end))
    return ranges


def scan_for_demos(data: bytes, start: int, end: int):
    """
    Scan a region of data for demo offset references.

    Returns list of dicts with demo reference details.
    """
    demos = []
    region = data[start:end]
    length = len(region)

    offset = 0
    while offset < length - 11:  # need at least 12 bytes
        if region[offset:offset + 4] == PATTERN_A and region[offset + 8:offset + 12] == PATTERN_B:
            demo_offset_bytes = region[offset + 4:offset + 8]
            demo_offset_hex = demo_offset_bytes.hex()
            abs_pos = start + offset

            raw = region[offset:offset + 12]
            raw_hex = raw[:4].hex() + " " + raw[4:8].hex() + " " + raw[8:12].hex()

            demos.append({
                "pos": abs_pos,
                "demo_offset_hex": demo_offset_hex,
                "is_null": demo_offset_hex == "ffffffff",
                "raw_hex": raw_hex,
            })
            offset += 12
        else:
            offset += 1

    return demos


def main():
    parser = argparse.ArgumentParser(
        description='Scan MGS1 STAGE.DIR for demo (cutscene) references by stage')
    parser.add_argument('filename', help='Path to STAGE.DIR file')
    parser.add_argument('--json', dest='json_out', help='Write results to JSON file')
    parser.add_argument('--full', action='store_true',
                        help='Scan every byte instead of just the .bin/.gcx regions')
    args = parser.parse_args()

    with open(args.filename, 'rb') as f:
        data = f.read()

    toc = parse_master_toc(data)

    # Print TOC
    print("========== STAGE.DIR TABLE OF CONTENTS ==========")
    print(f"{'Stage':<12} {'Block':>8} {'Start':>12} {'End':>12} {'Size':>10}")
    print("-" * 60)
    for name, start, end in toc:
        print(f"{name:<12} {start // SECTOR_SIZE:>8} 0x{start:08X} 0x{end:08X} {end - start:>10}")
    print(f"  Total stages: {len(toc)}")

    # Scan each stage for demo references
    results = {}
    total_demos = 0

    ranges = scan_ranges(data, args.full)
    scanned_bytes = sum(e - s for rs in ranges.values() for s, e in rs)
    print(f"  Scanning {scanned_bytes} bytes "
          f"({scanned_bytes / len(data) * 100:.1f}% of the archive"
          f"{'' if args.full else ', .bin/.gcx only'})")

    for name, start, end in toc:
        demos = []
        for r_start, r_end in ranges.get(name, []):
            demos.extend(scan_for_demos(data, r_start, r_end))
        demos.sort(key=lambda d: d["pos"])
        if demos:
            results[name] = demos
            total_demos += len(demos)

    # Print results grouped by stage
    print(f"\n========== DEMO REFERENCES BY STAGE ==========")
    for name, start, end in toc:
        if name not in results:
            continue
        demos = results[name]
        active = [d for d in demos if not d["is_null"]]
        null = [d for d in demos if d["is_null"]]
        print(f"\n  --- {name} (0x{start:08X} - 0x{end:08X}, {len(demos)} refs, "
              f"{len(active)} active, {len(null)} null) ---")
        for d in demos:
            label = "NULL" if d["is_null"] else d["demo_offset_hex"]
            print(f"    pos: 0x{d['pos']:08X}  demo_off: {label}  raw: {d['raw_hex']}")

    stages_with_demos = len(results)
    print(f"\n  Total: {total_demos} demo refs across {stages_with_demos} stages")

    # Summarize demo offset usage across all stages
    print(f"\n========== DEMO OFFSET SUMMARY ==========")
    offset_usage: dict[str, list[str]] = {}
    for name, demos in results.items():
        for d in demos:
            if d["is_null"]:
                continue
            dh = d["demo_offset_hex"]
            if dh not in offset_usage:
                offset_usage[dh] = []
            offset_usage[dh].append(name)

    print(f"{'Demo Offset':>14} {'Count':>6}  Stages")
    print("-" * 60)
    for dh in sorted(offset_usage.keys()):
        stages = offset_usage[dh]
        unique_stages = sorted(set(stages))
        print(f"  {dh:>12} {len(stages):>6}  {', '.join(unique_stages)}")

    null_count = sum(1 for demos in results.values() for d in demos if d["is_null"])
    print(f"\n  Unique demo offsets: {len(offset_usage)} (+{null_count} null refs)")

    # JSON output
    if args.json_out:
        json_data = {
            "source": args.filename,
            "total_demos": total_demos,
            "stages_with_demos": stages_with_demos,
            "by_stage": {},
            "by_demo_offset": {},
        }
        for name, demos in results.items():
            json_data["by_stage"][name] = [
                {
                    "pos": d["pos"],
                    "pos_hex": f"0x{d['pos']:08X}",
                    "demo_offset_hex": d["demo_offset_hex"],
                    "is_null": d["is_null"],
                    "raw_hex": d["raw_hex"],
                }
                for d in demos
            ]
        for dh in sorted(offset_usage.keys()):
            json_data["by_demo_offset"][dh] = sorted(set(offset_usage[dh]))

        with open(args.json_out, 'w') as f:
            json.dump(json_data, f, indent=2)
        print(f"\nJSON results written to {args.json_out}")


if __name__ == "__main__":
    main()
