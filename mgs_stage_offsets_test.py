#!/usr/bin/env python3
"""
Round-trip test for the STAGE.DIR reference scanner and offset adjuster.

Two properties are checked against a real STAGE.DIR:

  1. Identity  -- adjusting with old == new must leave the file byte-identical.
  2. Round-trip -- after shifting every reference by a known delta, re-scanning
     the output must decode exactly the shifted offsets, and no byte outside a
     patched reference field may have changed.

Usage:
  python3 mgs_stage_offsets_test.py STAGE.DIR [--integral]
"""

import argparse
import sys

import mgs_stage_refs as R
from mgs_stage_index import build_index

SECTOR_SIZE = 0x800
# One sector, so shifted VOX/Integral-RADIO offsets stay 0x800-aligned.
DELTA = SECTOR_SIZE
# zmovie values are 16-bit name hashes, not offsets -- nudge them by 1 instead.
ZMOVIE_DELTA = 1


def run(path, integral=False):
    with open(path, "rb") as f:
        original = f.read()

    index = build_index(original)
    refs = R.find_references(original, integral=integral, index=index)
    print(f"{path}: {len(original)} bytes, {len(index)} files, "
          f"{len(refs)} references")

    failures = []

    # ── 1. identity ────────────────────────────────────────────────────────
    data = bytearray(original)
    for ref in refs:
        if ref.is_null:
            continue
        R.patch_reference(data, ref, ref.offset)
    if bytes(data) == original:
        print("  identity patch: byte-identical OK")
    else:
        diff = sum(1 for a, b in zip(data, original) if a != b)
        failures.append(f"identity patch changed {diff} bytes")
        print(f"  identity patch: FAIL ({diff} bytes changed)")

    # ── 2. shift round-trip ────────────────────────────────────────────────
    data = bytearray(original)
    expected = {}
    skipped = 0
    for ref in refs:
        if ref.is_null:
            continue
        delta = ZMOVIE_DELTA if ref.kind == "zmovie" else DELTA
        new_offset = ref.offset + delta
        # Fields are narrow; skip anything that would overflow rather than
        # reporting a spurious failure.
        if ref.kind == "radio" and not ref.extra["integral"] \
                and new_offset > 0xFFFFFF:
            skipped += 1
            continue
        if ref.kind == "zmovie" and new_offset > 0xFFFF:
            skipped += 1
            continue
        try:
            R.patch_reference(data, ref, new_offset)
        except ValueError:
            skipped += 1
            continue
        expected[(ref.kind, ref.value_pos)] = new_offset

    shifted = bytes(data)
    reread = R.find_references(shifted, integral=integral,
                               index=build_index(shifted))

    got = {(r.kind, r.value_pos): r.offset for r in reread}
    mismatched = [k for k, v in expected.items() if got.get(k) != v]
    if mismatched:
        failures.append(f"{len(mismatched)} references did not read back shifted")
        print(f"  shift round-trip: FAIL ({len(mismatched)} of {len(expected)})")
        for k in mismatched[:5]:
            kind, pos = k
            print(f"    {kind} @ 0x{pos:08X}: expected 0x{expected[k]:X}, "
                  f"got {got.get(k) and hex(got[k])}")
    else:
        print(f"  shift round-trip: {len(expected)} references OK"
              f"{f' ({skipped} skipped, would overflow)' if skipped else ''}")

    # ── 3. blast radius ────────────────────────────────────────────────────
    allowed = set()
    for ref in refs:
        if ref.is_null:
            continue
        allowed.update(range(ref.value_pos, ref.value_pos + ref.value_len))
    stray = [i for i in range(len(original))
             if original[i] != shifted[i] and i not in allowed]
    if stray:
        failures.append(f"{len(stray)} bytes changed outside reference fields")
        print(f"  blast radius: FAIL ({len(stray)} stray bytes, "
              f"first at 0x{stray[0]:08X})")
    else:
        print("  blast radius: only reference fields touched OK")

    return failures


def main():
    parser = argparse.ArgumentParser(
        description="Round-trip test the STAGE.DIR offset adjuster")
    parser.add_argument("stage", help="Path to STAGE.DIR")
    parser.add_argument("--integral", action="store_true",
                        help="Integral disc RADIO reference format")
    args = parser.parse_args()

    failures = run(args.stage, integral=args.integral)
    print()
    if failures:
        print("TESTS FAILED:")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
