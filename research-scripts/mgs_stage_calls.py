#!/usr/bin/env python3
"""
MGS1 STAGE.DIR Radio Call Reference Scanner

Scans a STAGE.DIR archive for GCL radio call references and reports which
RADIO.DAT call offsets are referenced by each stage. Useful for cataloguing
call prevalence and per-stage usage.

Call reference pattern (8 bytes):
  [0x01] [freq_hi] [freq_lo] [0x0A] [call_offset: 4 bytes]

The frequency bytes identify the codec contact. The call offset points into
RADIO.DAT where the actual dialogue data lives.

Only the GCL-bearing regions of the archive (.bin stage overlays and .gcx
scripts, ~14% of the file) are scanned; see mgs_stage_index.  Pass --full to
sweep every byte, which is ~7x slower and turns up false positives in texture
and audio data.

Usage:
  python3 mgs_stage_calls.py <STAGE.DIR> [--json output.json] [--integral]
"""

import os
import sys
import struct
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mgs_stage_index import build_index, iter_regions, CODE_EXTENSIONS

SECTOR_SIZE = 0x800

# Known codec frequencies (big-endian uint16 values)
FREQ_NAMES = {
    0x3705: "Campbell   (140.85)",
    0x3710: "Mei Ling   (140.96)",
    0x36BF: "Meryl      (140.15)",
    0x3720: "Otacon     (141.12)",
    0x3748: "Nastasha   (141.52)",
    0x3764: "Miller     (141.80)",
    0x36E0: "Deepthroat (140.48)",
    0x36B7: "Staff      (140.07)",
    0x36BB: "???        (140.11)",
    0x36BC: "???        (140.12)",
    0x37AC: "Nastasha?  (142.52)",
}

FREQ_SET = set(FREQ_NAMES.keys())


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
    extensions = None if full else CODE_EXTENSIONS
    for region in iter_regions(build_index(data), extensions):
        ranges.setdefault(region.stage_name, []).append((region.start, region.end))
    return ranges


def scan_for_calls(data: bytes, start: int, end: int, integral: bool = False):
    """
    Scan a region of data for radio call references.

    Returns list of dicts with call details.
    """
    calls = []
    region = data[start:end]
    length = len(region)

    for offset in range(length - 7):  # need at least 8 bytes
        if region[offset] != 0x01:
            continue
        if region[offset + 3] != 0x0A:
            continue

        freq = struct.unpack('>H', region[offset + 1:offset + 3])[0]
        if freq not in FREQ_SET:
            continue

        # Extract RADIO.DAT offset
        if integral:
            radio_block = struct.unpack('>H', region[offset + 6:offset + 8])[0]
            radio_offset = radio_block * SECTOR_SIZE
        else:
            radio_block = None
            radio_offset = struct.unpack('>I', b'\x00' + region[offset + 5:offset + 8])[0]

        abs_pos = start + offset
        call = {
            "pos": abs_pos,
            "freq": freq,
            "freq_name": FREQ_NAMES.get(freq, f"unknown ({freq:#06x})"),
            "radio_offset": radio_offset,
            "raw_hex": region[offset:offset + 8].hex(),
        }
        if radio_block is not None:
            call["radio_block"] = radio_block
        calls.append(call)

    return calls


def main():
    parser = argparse.ArgumentParser(
        description='Scan MGS1 STAGE.DIR for radio call references by stage')
    parser.add_argument('filename', help='Path to STAGE.DIR file')
    parser.add_argument('--json', dest='json_out', help='Write results to JSON file')
    parser.add_argument('--integral', action='store_true',
                        help='Use Integral format (2-byte block index for radio offset)')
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

    # Scan each stage for call references
    results = {}
    total_calls = 0

    ranges = scan_ranges(data, args.full)
    scanned_bytes = sum(e - s for rs in ranges.values() for s, e in rs)
    print(f"  Scanning {scanned_bytes} bytes "
          f"({scanned_bytes / len(data) * 100:.1f}% of the archive"
          f"{'' if args.full else ', .bin/.gcx only'})")

    for name, start, end in toc:
        calls = []
        for r_start, r_end in ranges.get(name, []):
            calls.extend(scan_for_calls(data, r_start, r_end,
                                        integral=args.integral))
        calls.sort(key=lambda c: c["pos"])
        if calls:
            results[name] = calls
            total_calls += len(calls)

    # Print results grouped by stage
    print(f"\n========== RADIO CALLS BY STAGE ==========")
    for name, start, end in toc:
        if name not in results:
            continue
        calls = results[name]
        print(f"\n  --- {name} (0x{start:08X} - 0x{end:08X}, {len(calls)} calls) ---")
        for c in calls:
            aligned = "(0x800-aligned)" if c["radio_offset"] % SECTOR_SIZE == 0 else "(NOT aligned)"
            if "radio_block" in c:
                offset_str = (f"block: {c['radio_block']} (0x{c['radio_block']:04X})  "
                              f"byte_off: {c['radio_offset']} (0x{c['radio_offset']:06X})")
            else:
                offset_str = f"radio_off: {c['radio_offset']} (0x{c['radio_offset']:06X})"
            print(f"    pos: 0x{c['pos']:08X}  {c['freq_name']}  "
                  f"{offset_str}  raw: {c['raw_hex']}  {aligned}")

    stages_with_calls = len(results)
    print(f"\n  Total: {total_calls} call refs across {stages_with_calls} stages")

    # Summarize radio offset usage across all stages
    print(f"\n========== RADIO OFFSET SUMMARY ==========")
    offset_usage: dict[int, list[str]] = {}
    for name, calls in results.items():
        for c in calls:
            ro = c["radio_offset"]
            if ro not in offset_usage:
                offset_usage[ro] = []
            offset_usage[ro].append(name)

    if args.integral:
        print(f"{'Block':>8} {'Radio Offset':>14} {'Hex':>10} {'Count':>6}  Stages")
        print("-" * 80)
        for ro in sorted(offset_usage.keys()):
            stages = offset_usage[ro]
            unique_stages = sorted(set(stages))
            print(f"{ro // SECTOR_SIZE:>8} {ro:>14} 0x{ro:06X} {len(stages):>6}  {', '.join(unique_stages)}")
    else:
        print(f"{'Radio Offset':>14} {'Hex':>10} {'Count':>6}  Stages")
        print("-" * 70)
        for ro in sorted(offset_usage.keys()):
            stages = offset_usage[ro]
            unique_stages = sorted(set(stages))
            print(f"{ro:>14} 0x{ro:06X} {len(stages):>6}  {', '.join(unique_stages)}")
    print(f"\n  Unique radio offsets: {len(offset_usage)}")

    # Frequency summary
    print(f"\n========== FREQUENCY SUMMARY ==========")
    freq_count: dict[int, int] = {}
    for calls in results.values():
        for c in calls:
            freq_count[c["freq"]] = freq_count.get(c["freq"], 0) + 1
    for freq in sorted(freq_count.keys()):
        name = FREQ_NAMES.get(freq, f"unknown ({freq:#06x})")
        print(f"  {name}: {freq_count[freq]} references")

    # JSON output
    if args.json_out:
        json_data = {
            "source": args.filename,
            "integral": args.integral,
            "total_calls": total_calls,
            "stages_with_calls": stages_with_calls,
            "by_stage": {},
            "by_radio_offset": {},
        }
        for name, calls in results.items():
            stage_calls = []
            for c in calls:
                entry = {
                    "pos": c["pos"],
                    "pos_hex": f"0x{c['pos']:08X}",
                    "freq": c["freq"],
                    "freq_name": c["freq_name"],
                    "radio_offset": c["radio_offset"],
                    "radio_offset_hex": f"0x{c['radio_offset']:06X}",
                    "raw_hex": c["raw_hex"],
                }
                if "radio_block" in c:
                    entry["radio_block"] = c["radio_block"]
                stage_calls.append(entry)
            json_data["by_stage"][name] = stage_calls
        for ro in sorted(offset_usage.keys()):
            json_data["by_radio_offset"][str(ro)] = sorted(set(offset_usage[ro]))

        with open(args.json_out, 'w') as f:
            json.dump(json_data, f, indent=2)
        print(f"\nJSON results written to {args.json_out}")


if __name__ == "__main__":
    main()
