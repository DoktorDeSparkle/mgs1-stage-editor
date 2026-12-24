#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Offset Adjuster

Rewrites the references STAGE.DIR holds into the other game archives after
those archives have been rebuilt and their entries have moved.

Offset maps are JSON objects of ``{entry_id: "hex byte offset"}`` -- the same
shape the extraction tools already emit, e.g.::

    {"01": "00003800", "02": "0001f000", ...}

Old and new maps are joined on the entry id, so an entry the new map does not
mention is left untouched.

Usage:
  python3 mgs_stage_offsets.py STAGE.DIR -o STAGE-new.DIR \\
      --demo old-demo.json new-demo.json \\
      --vox  old-vox.json  new-vox.json  \\
      --radio old-radio.json new-radio.json [--radio-sizes sizes.json]

  python3 mgs_stage_offsets.py STAGE.DIR --report        # scan only, no writes
"""

import argparse
import json
import os
import sys
from collections import Counter

import mgs_stage_refs as R
from mgs_stage_index import build_index, CODE_EXTENSIONS

# Rough sanity bounds for a decoded reference, used to flag suspect matches.
ARCHIVE_LIMITS = {
    "radio":  0xFFFFFF,      # 3-byte field
    "demo":   0x1000_0000,   # DEMO.DAT is ~258 MB
    "vox":    0x1000_0000,   # VOX.DAT is ~202 MB
    "zmovie": 0xFFFF,        # a movie name hash, not an offset
}

ALL_KINDS = ("radio", "demo", "vox", "zmovie")


def load_offsets(path):
    """Load an offsets JSON as {entry_id: int byte offset}."""
    with open(path) as f:
        raw = json.load(f)
    out = {}
    for key, value in raw.items():
        if isinstance(value, str):
            out[key] = int(value, 16)
        elif isinstance(value, int):
            out[key] = value
        else:
            raise ValueError(f"{path}: entry {key!r} is not a hex string or int")
    return out


def build_offset_map(old_path, new_path):
    """Join two offsets files into {old_byte_offset: new_byte_offset}."""
    old = load_offsets(old_path)
    new = load_offsets(new_path)

    mapping = {}
    missing = []
    for key, old_off in old.items():
        if key not in new:
            missing.append(key)
            continue
        mapping[old_off] = new[key]

    collisions = len(old) - len(missing) - len(mapping)
    return mapping, missing, collisions


def adjust(data, refs, mapping, kind, sizes=None, verbose=False):
    """Patch every reference of ``kind`` whose offset appears in ``mapping``.

    Returns (changed, unchanged, unmapped, errors).
    """
    changed = unchanged = unmapped = 0
    errors = []

    for ref in refs:
        if ref.kind != kind:
            continue
        if ref.is_null:
            continue

        new_offset = mapping.get(ref.offset)
        if new_offset is None:
            unmapped += 1
            if verbose:
                print(f"    0x{ref.pos:08X} [{ref.stage}/{ref.ext}] "
                      f"offset 0x{ref.offset:06X} not in the offset map")
            continue

        call_size = 0
        if kind == "radio" and sizes is not None:
            call_size = sizes.get(ref.offset, 0)

        try:
            if R.patch_reference(data, ref, new_offset, call_size=call_size):
                changed += 1
                if verbose:
                    print(f"    0x{ref.pos:08X} [{ref.stage}/{ref.ext}] "
                          f"0x{ref.offset:06X} -> 0x{new_offset:06X}")
            else:
                unchanged += 1
        except ValueError as exc:
            errors.append(f"0x{ref.pos:08X} [{ref.stage}]: {exc}")

    return changed, unchanged, unmapped, errors


def check_radio_format(data, index, extensions, mapping, integral):
    """Guard against running an Integral disc without --integral (or vice versa).

    There is no reliable structural tell: Integral's RADIO.DAT is 12.6 MB, so
    its references still decode to "plausible" offsets under the standard
    3-byte reading. The offset map settles it -- whichever reading matches more
    of the offsets the caller supplied is the right one.
    """
    scores = {}
    for mode in (False, True):
        refs = R.find_references(data, kinds=("radio",), integral=mode,
                                 index=index, extensions=extensions)
        hits = sum(1 for r in refs if r.offset in mapping)
        scores[mode] = (hits, len(refs))

    mine, other = scores[integral], scores[not integral]
    if other[0] > mine[0] * 2 and other[0] > 8:
        wanted = "--integral" if not integral else "no --integral"
        print(f"\nERROR: RADIO references look like the other disc format.")
        print(f"  as {'Integral' if integral else 'standard'}: "
              f"{mine[0]} of {mine[1]} references found in the offset map")
        print(f"  as {'standard' if integral else 'Integral'}: "
              f"{other[0]} of {other[1]} references found in the offset map")
        print(f"  Re-run with {wanted}.")
        return False
    return True


def report(refs, data_len):
    """Print what the scan found, flagging implausible values."""
    by_kind = Counter(r.kind for r in refs)
    print(f"\n{'kind':>7} {'refs':>7} {'null':>6} {'distinct':>9} {'suspect':>8}")
    print("-" * 42)
    for kind in ALL_KINDS:
        group = [r for r in refs if r.kind == kind]
        if not group:
            continue
        nulls = sum(1 for r in group if r.is_null)
        distinct = len({r.offset for r in group if not r.is_null})
        limit = ARCHIVE_LIMITS[kind]
        suspect = sum(1 for r in group if not r.is_null and r.offset > limit)
        print(f"{kind:>7} {len(group):>7} {nulls:>6} {distinct:>9} {suspect:>8}")
    print(f"\n  total references: {sum(by_kind.values())}")

    suspects = [r for r in refs
                if not r.is_null and r.offset > ARCHIVE_LIMITS[r.kind]]
    if suspects:
        print(f"\n  {len(suspects)} suspect match(es) -- decoded offset is larger "
              f"than the target archive could be:")
        for r in suspects[:10]:
            print(f"    {r.kind:>5} 0x{r.pos:08X} [{r.stage}/{r.ext}] "
                  f"-> 0x{r.offset:X}")
        if len(suspects) > 10:
            print(f"    ... and {len(suspects) - 10} more")


def main():
    parser = argparse.ArgumentParser(
        description="Adjust STAGE.DIR references after rebuilding the archives "
                    "they point at",
        epilog=R.ZMOVIE_NOTE,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", help="STAGE.DIR to read")
    parser.add_argument("-o", "--output",
                        help="Output path (default: alongside the input as "
                             "STAGE-adjusted.DIR; never overwrites in place "
                             "unless you name the input explicitly)")
    parser.add_argument("--demo", nargs=2, metavar=("OLD", "NEW"),
                        help="DEMO.DAT offsets before and after the rebuild")
    parser.add_argument("--vox", nargs=2, metavar=("OLD", "NEW"),
                        help="VOX.DAT offsets before and after the rebuild")
    parser.add_argument("--radio", nargs=2, metavar=("OLD", "NEW"),
                        help="RADIO.DAT offsets before and after the rebuild")
    parser.add_argument("--radio-sizes", metavar="JSON",
                        help="{offset_hex: call size} so the RADIO span byte "
                             "can be recomputed; without it the span byte is "
                             "left as-is")
    parser.add_argument("--integral", action="store_true",
                        help="Integral disc: 2-byte block index for RADIO refs")
    parser.add_argument("--report", action="store_true",
                        help="Scan and summarise only; write nothing")
    parser.add_argument("--full", action="store_true",
                        help="Scan every file rather than just .bin/.gcx "
                             "(slower, and prone to false positives)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    if not os.path.isfile(args.stage):
        print(f"ERROR: File not found: {args.stage}")
        sys.exit(1)

    jobs = [(kind, getattr(args, kind))
            for kind in ("radio", "demo", "vox")
            if getattr(args, kind)]
    # zmovie has no offset map: STAGE.DIR names movies, ZMOVIE.STR positions
    # them. It is reported, never patched here -- see mgs_zmovie_table.py.

    if not jobs and not args.report:
        parser.error("nothing to do -- pass --demo/--vox/--radio, or --report")

    with open(args.stage, "rb") as f:
        data = bytearray(f.read())

    print(f"Indexing {args.stage} ({len(data)} bytes)...")
    index = build_index(bytes(data))
    extensions = None if args.full else CODE_EXTENSIONS
    scanned = sum(r.size for r in index
                  if extensions is None or r.ext in extensions)
    print(f"  {len(index)} files; scanning {scanned} bytes "
          f"({scanned / len(data) * 100:.1f}% of the archive"
          f"{'' if args.full else ', .bin/.gcx only'})")

    kinds = tuple(k for k, _ in jobs) if jobs else ALL_KINDS
    refs = R.find_references(bytes(data), kinds=kinds, integral=args.integral,
                             index=index, extensions=extensions)
    print(f"  {len(refs)} references found")

    if args.report:
        report(refs, len(data))
        zmovie = [r for r in refs if r.kind == "zmovie"]
        if zmovie:
            ids = sorted({r.extra["movie_id"] for r in zmovie})
            print(f"\n  zmovie references name {len(ids)} movies: "
                  f"{', '.join(f'0x{i:04X}' for i in ids)}")
            print("  These are name hashes, not offsets. Movie positions live "
                  "in ZMOVIE.STR;\n  use mgs_zmovie_table.py to move a movie.")
        return

    total_changed = 0
    all_errors = []

    sizes = None
    if args.radio_sizes:
        sizes = {int(k, 16) if isinstance(k, str) else k: v
                 for k, v in json.load(open(args.radio_sizes)).items()}

    for kind, (old_path, new_path) in jobs:
        mapping, missing, collisions = build_offset_map(old_path, new_path)

        if kind == "radio" and not check_radio_format(
                bytes(data), index, extensions, mapping, args.integral):
            sys.exit(1)

        moved = sum(1 for old, new in mapping.items() if old != new)
        print(f"\n=== {kind.upper()} ===")
        print(f"  {len(mapping)} entries in the offset map ({moved} moved)")
        if missing:
            print(f"  WARNING: {len(missing)} entries missing from the new map: "
                  f"{', '.join(missing[:8])}"
                  f"{' ...' if len(missing) > 8 else ''}")
        if collisions:
            print(f"  WARNING: {collisions} duplicate old offsets collapsed")

        if kind == "radio" and sizes is None:
            print("  NOTE: no --radio-sizes given; the span byte is preserved "
                  "as-is, which is only safe if the call's position within its "
                  "sector did not change")

        changed, unchanged, unmapped, errors = adjust(
            data, refs, mapping, kind, sizes=sizes, verbose=args.verbose)
        print(f"  patched:  {changed}")
        print(f"  already correct: {unchanged}")
        print(f"  not in map: {unmapped}")
        if errors:
            print(f"  ERRORS: {len(errors)}")
            for e in errors[:10]:
                print(f"    {e}")
        total_changed += changed
        all_errors.extend(errors)

    if all_errors:
        print(f"\n{len(all_errors)} reference(s) could not be patched -- "
              f"output NOT written")
        sys.exit(1)

    output = args.output
    if output is None:
        root, ext = os.path.splitext(args.stage)
        output = f"{root}-adjusted{ext}"

    with open(output, "wb") as f:
        f.write(bytes(data))
    print(f"\nWrote {output} ({total_changed} references patched)")


if __name__ == "__main__":
    main()
