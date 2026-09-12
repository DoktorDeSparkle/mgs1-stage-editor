#!/usr/bin/env python3
"""
MGS1 PSX ZMOVIE.STR Movie Table Tool

ZMOVIE.STR opens with a movie table that maps each movie's *name hash* to the
sector it starts at.  STAGE.DIR names movies by that hash and never stores a
position, so when a movie moves this table is the only thing that has to
change -- see mgs_stage_refs.scan_zmovie.

Layout of the first 0x920 block::

    +0x00  8 bytes   XA subheader
    +0x08  uint32    entry count (4 on every retail disc)
    +0x0C  entries, 8 bytes each:
             uint16  movie name hash   (e.g. 0x6137)
             uint16  frame count
             uint32  start sector, relative to the start of ZMOVIE.STR

Sectors are 0x920 (2336) bytes: the game adds ZMOVIE.STR's own LBA to this
value and hands the result straight to the CD BIOS.

Usage:
  python3 mgs_zmovie_table.py ZMOVIE.STR                       # report
  python3 mgs_zmovie_table.py ZMOVIE.STR --stage STAGE.DIR     # cross-check
  python3 mgs_zmovie_table.py ZMOVIE.STR -o NEW.STR --set 6137=5200 ...
  python3 mgs_zmovie_table.py ZMOVIE.STR -o NEW.STR --offsets new.json
  python3 mgs_zmovie_table.py ZMOVIE.STR -o NEW.STR --relayout
"""

import argparse
import json
import os
import struct
import sys

BLOCK_SIZE = 0x920          # 2336-byte raw XA sector
SUBHEADER_SIZE = 8
COUNT_OFFSET = SUBHEADER_SIZE
TABLE_OFFSET = SUBHEADER_SIZE + 4
ENTRY_SIZE = 8
MAX_ENTRIES = 8             # FS_MOVIE_FILE_TABLE holds 8


class MovieEntry:
    __slots__ = ("index", "movie_id", "frames", "sector")

    def __init__(self, index, movie_id, frames, sector):
        self.index = index
        self.movie_id = movie_id
        self.frames = frames
        self.sector = sector

    def __repr__(self):
        return (f"MovieEntry(#{self.index} id=0x{self.movie_id:04X} "
                f"frames={self.frames} sector={self.sector})")


def read_table(data):
    """Parse the movie table. Returns a list of MovieEntry."""
    if len(data) < BLOCK_SIZE:
        raise ValueError(f"file is shorter than one {BLOCK_SIZE}-byte block")

    count = struct.unpack_from("<I", data, COUNT_OFFSET)[0]
    if not 0 < count <= MAX_ENTRIES:
        raise ValueError(
            f"implausible movie count {count} at 0x{COUNT_OFFSET:X} "
            f"-- is this really a ZMOVIE.STR?")

    entries = []
    for i in range(count):
        off = TABLE_OFFSET + i * ENTRY_SIZE
        movie_id, frames = struct.unpack_from("<HH", data, off)
        sector = struct.unpack_from("<I", data, off + 4)[0]
        entries.append(MovieEntry(i, movie_id, frames, sector))
    return entries


def write_table(data, entries):
    """Write entries back into a mutable buffer. Only the table bytes change."""
    for entry in entries:
        off = TABLE_OFFSET + entry.index * ENTRY_SIZE
        struct.pack_into("<HH", data, off, entry.movie_id, entry.frames)
        struct.pack_into("<I", data, off + 4, entry.sector)


def relayout(entries, total_sectors):
    """Recompute sectors by packing movies back to back in table order.

    The first movie starts at sector 1 (the table occupies sector 0) and each
    subsequent movie starts where the previous one ended, preserving the
    original gaps' absence. Sizes come from the *current* spacing, so this only
    makes sense when nothing has been resized -- it exists to verify the model.
    """
    sizes = []
    ordered = sorted(entries, key=lambda e: e.sector)
    for i, entry in enumerate(ordered):
        end = ordered[i + 1].sector if i + 1 < len(ordered) else total_sectors
        sizes.append(end - entry.sector)

    cursor = 1
    for entry, size in zip(ordered, sizes):
        entry.sector = cursor
        cursor += size
    return entries


def parse_set(values):
    """Parse --set ID=SECTOR arguments into {movie_id: sector}."""
    out = {}
    for item in values:
        if "=" not in item:
            raise ValueError(f"--set expects ID=SECTOR, got {item!r}")
        key, value = item.split("=", 1)
        out[int(key, 16)] = int(value, 0)
    return out


def load_offsets(path):
    """Load {movie_id_hex: sector} from JSON. Values may be ints or hex strings."""
    with open(path) as f:
        raw = json.load(f)
    out = {}
    for key, value in raw.items():
        movie_id = int(key, 16)
        out[movie_id] = int(value, 16) if isinstance(value, str) else value
    return out


def cross_check(entries, stage_path):
    """Report how the table lines up with the movie ids STAGE.DIR names."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from mgs_stage_index import build_index
    import mgs_stage_refs as refs_mod

    with open(stage_path, "rb") as f:
        stage = f.read()

    refs = refs_mod.find_references(stage, kinds=("zmovie",),
                                    index=build_index(stage))
    by_id = {}
    for ref in refs:
        by_id.setdefault(ref.extra["movie_id"], set()).add(ref.stage)

    table_ids = {e.movie_id for e in entries}
    print(f"\nSTAGE.DIR cross-check ({len(refs)} references, "
          f"{len(by_id)} distinct movie ids)")
    print(f"{'id':>8} {'in table':>9}  stages")
    print("-" * 60)
    for movie_id in sorted(by_id):
        mark = "yes" if movie_id in table_ids else "other disc"
        print(f"  0x{movie_id:04X} {mark:>9}  {', '.join(sorted(by_id[movie_id]))}")

    orphans = table_ids - set(by_id)
    if orphans:
        print(f"\n  WARNING: in the table but never named by STAGE.DIR: "
              f"{', '.join(f'0x{o:04X}' for o in sorted(orphans))}")
    else:
        print("\n  Every movie in this table is referenced by STAGE.DIR.")


def main():
    parser = argparse.ArgumentParser(
        description="Read or rewrite the movie table at the head of ZMOVIE.STR",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("zmovie", help="Path to ZMOVIE.STR")
    parser.add_argument("-o", "--output",
                        help="Write the patched file here (default: report only)")
    parser.add_argument("--set", dest="sets", action="append", default=[],
                        metavar="ID=SECTOR",
                        help="Set one movie's start sector, e.g. --set 6137=5200")
    parser.add_argument("--offsets", metavar="JSON",
                        help="{movie_id_hex: sector} map to apply")
    parser.add_argument("--relayout", action="store_true",
                        help="Repack movies back to back from sector 1")
    parser.add_argument("--stage", metavar="STAGE.DIR",
                        help="Cross-check against the movie ids STAGE.DIR names")
    args = parser.parse_args()

    if not os.path.isfile(args.zmovie):
        print(f"ERROR: File not found: {args.zmovie}")
        sys.exit(1)

    with open(args.zmovie, "rb") as f:
        data = bytearray(f.read())

    try:
        entries = read_table(data)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

    total_sectors = len(data) // BLOCK_SIZE
    print(f"{args.zmovie}: {len(data)} bytes "
          f"({total_sectors} sectors of 0x{BLOCK_SIZE:X}), "
          f"{len(entries)} movies")
    print(f"\n{'#':>2} {'id':>8} {'frames':>7} {'sector':>8} {'byte offset':>12}"
          f" {'span':>8}")
    print("-" * 52)
    ordered = sorted(entries, key=lambda e: e.sector)
    for i, entry in enumerate(ordered):
        end = ordered[i + 1].sector if i + 1 < len(ordered) else total_sectors
        print(f"{entry.index:>2}   0x{entry.movie_id:04X} {entry.frames:>7} "
              f"{entry.sector:>8} 0x{entry.sector * BLOCK_SIZE:>10X} "
              f"{end - entry.sector:>8}")

    if args.stage:
        cross_check(entries, args.stage)

    updates = {}
    if args.offsets:
        updates.update(load_offsets(args.offsets))
    if args.sets:
        try:
            updates.update(parse_set(args.sets))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            sys.exit(1)

    if not updates and not args.relayout:
        if args.output:
            print("\nNothing to change -- pass --set, --offsets or --relayout")
        return

    if args.relayout:
        relayout(entries, total_sectors)

    by_id = {e.movie_id: e for e in entries}
    unknown = [m for m in updates if m not in by_id]
    if unknown:
        print(f"\nERROR: movie id(s) not in this table: "
              f"{', '.join(f'0x{m:04X}' for m in unknown)}")
        sys.exit(1)
    for movie_id, sector in updates.items():
        by_id[movie_id].sector = sector

    print(f"\n{'#':>2} {'id':>8} {'new sector':>11}")
    print("-" * 26)
    for entry in entries:
        print(f"{entry.index:>2}   0x{entry.movie_id:04X} {entry.sector:>11}")

    over = [e for e in entries if e.sector >= total_sectors]
    if over:
        print(f"\nWARNING: {len(over)} movie(s) start past the end of the file")

    if not args.output:
        print("\n(no --output given, nothing written)")
        return

    write_table(data, entries)
    with open(args.output, "wb") as f:
        f.write(bytes(data))
    print(f"\nWrote {args.output}")


if __name__ == "__main__":
    main()
