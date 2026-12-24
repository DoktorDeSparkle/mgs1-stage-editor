#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Region Index

Builds an in-memory map of every file inside a STAGE.DIR without writing
anything to disk, so that tools which hunt for byte patterns (radio call refs,
demo refs, VOX refs, ...) can scan only the regions that can actually contain
them instead of sweeping the whole 70 MB archive.

GCL bytecode -- the only place reference tags live -- is stored in the GCX
script files (extension letter 'g' -> .gcx).  The stage overlay (.bin, loaded
from the .sound region) is scanned too, since it is code.  Everything else is textures, models, audio and animation,
which both wastes scan time and produces false-positive matches.

Usage as a module:
    from mgs_stage_index import build_index, iter_regions

    index = build_index(data)
    for region in iter_regions(index, CODE_EXTENSIONS):
        scan(data, region.start, region.end)

Usage as a script (diagnostics):
    python3 mgs_stage_index.py STAGE.DIR [--ext gcx,bin] [--stage s10a]
"""

import argparse
import struct
import sys
from dataclasses import dataclass

from mgs_stage_extract import SECTOR_SIZE, align_up, get_extension, read_toc_entries

# File types that hold GCL bytecode, and therefore reference tags.
CODE_EXTENSIONS = frozenset({"gcx", "bin"})


@dataclass(frozen=True)
class Region:
    """One file inside one stage, located absolutely within STAGE.DIR."""
    stage_name: str
    stage_index: int
    stage_start: int
    file_index: int
    file_id: int
    family: int
    type: int
    ext: str
    start: int          # absolute offset in STAGE.DIR
    end: int            # absolute end (exclusive)
    is_c_family: bool

    @property
    def size(self):
        return self.end - self.start


def parse_master_toc(data: bytes):
    """Parse the master TOC; return a list of (name, start, end) tuples."""
    entries = []
    pos = 4
    while pos + 12 <= len(data) and pos < SECTOR_SIZE:
        name_bytes = data[pos:pos + 8]
        if name_bytes == b'\x00' * 8:
            break
        block = struct.unpack_from("<I", data, pos + 8)[0]
        entries.append((name_bytes.rstrip(b'\x00').decode('ascii', 'replace'),
                        block * SECTOR_SIZE))
        pos += 12

    toc = []
    for i, (name, start) in enumerate(entries):
        end = entries[i + 1][1] if i + 1 < len(entries) else len(data)
        toc.append((name, start, end))
    return toc


def index_stage(data: bytes, stage_name: str, stage_index: int,
                stage_start: int, stage_end: int):
    """Return the Regions for a single stage.

    Mirrors the layout in mgs_stage_extract.extract_stage_files: normal files
    ahead of the c-family terminator, then the packed c-family region, then any
    normal files listed after the terminator.
    """
    stage = data[stage_start:stage_end]
    if len(stage) < 8:
        return []

    entries = read_toc_entries(stage, 4)
    if not entries:
        return []

    data_start = align_up(4 + (len(entries) + 1) * 8, SECTOR_SIZE)

    term_idx = next((i for i, e in enumerate(entries) if e.get("is_c_terminator")),
                    None)
    if term_idx is None:
        pre, c_entries, post, c_total = entries, [], [], None
    else:
        pre = [e for e in entries[:term_idx] if not e["is_c_family"]]
        c_entries = [e for e in entries[:term_idx] if e["is_c_family"]]
        post = entries[term_idx + 1:]
        c_total = entries[term_idx]["size"]

    regions = []
    file_index = 0
    cursor = data_start

    def add(entry, rel_start, rel_end, is_c):
        nonlocal file_index
        start = stage_start + rel_start
        end = min(stage_start + rel_end, stage_end)
        if end > start:
            regions.append(Region(
                stage_name=stage_name,
                stage_index=stage_index,
                stage_start=stage_start,
                file_index=file_index,
                file_id=entry["file_id"],
                family=entry["family"],
                type=entry["type"],
                ext=get_extension(entry["family"], entry["type"]),
                start=start,
                end=end,
                is_c_family=is_c,
            ))
        file_index += 1

    for entry in pre:
        size = entry["size"]
        if size:
            add(entry, cursor, cursor + size, False)
            cursor = align_up(cursor + size, SECTOR_SIZE)
        else:
            file_index += 1

    if c_entries:
        c_base = cursor
        for i, entry in enumerate(c_entries):
            rel = entry["size"]
            nxt = (c_entries[i + 1]["size"] if i + 1 < len(c_entries)
                   else (c_total if c_total is not None else rel))
            if nxt > rel:
                add(entry, c_base + rel, c_base + nxt, True)
            else:
                file_index += 1
        if c_total is not None:
            cursor = align_up(c_base + c_total, SECTOR_SIZE)

    for entry in post:
        size = entry["size"]
        if size:
            add(entry, cursor, cursor + size, False)
            cursor = align_up(cursor + size, SECTOR_SIZE)
        else:
            file_index += 1

    return regions


def build_index(data: bytes):
    """Index every file in every stage.  Returns a flat list of Regions."""
    regions = []
    for stage_index, (name, start, end) in enumerate(parse_master_toc(data)):
        regions.extend(index_stage(data, name, stage_index, start, end))
    return regions


def iter_regions(index, extensions=None, stages=None):
    """Yield the Regions matching an extension set and/or a stage-name set."""
    for region in index:
        if extensions is not None and region.ext not in extensions:
            continue
        if stages is not None and region.stage_name not in stages:
            continue
        yield region


def coverage(index, extensions=None):
    """Return (scanned_bytes, total_bytes) for the given extension filter."""
    total = sum(r.size for r in index)
    scanned = sum(r.size for r in iter_regions(index, extensions))
    return scanned, total


def main():
    parser = argparse.ArgumentParser(
        description="Index the files inside a STAGE.DIR archive")
    parser.add_argument("filename", help="Path to STAGE.DIR")
    parser.add_argument("--ext", help="Comma-separated extensions to list "
                                      "(default: all)")
    parser.add_argument("--stage", help="Comma-separated stage names to list")
    parser.add_argument("--summary", action="store_true",
                        help="Only print per-extension totals")
    args = parser.parse_args()

    with open(args.filename, "rb") as f:
        data = f.read()

    index = build_index(data)
    exts = frozenset(args.ext.split(",")) if args.ext else None
    stages = frozenset(args.stage.split(",")) if args.stage else None

    by_ext = {}
    for region in index:
        stat = by_ext.setdefault(region.ext, [0, 0])
        stat[0] += 1
        stat[1] += region.size

    print(f"{args.filename}: {len(data)} bytes, {len(index)} files")
    print(f"\n{'ext':>8} {'files':>7} {'bytes':>12} {'share':>7}")
    print("-" * 38)
    total = sum(v[1] for v in by_ext.values())
    for ext, (count, size) in sorted(by_ext.items(), key=lambda kv: -kv[1][1]):
        print(f"{ext:>8} {count:>7} {size:>12} {size / total * 100:>6.2f}%")

    scanned, indexed = coverage(index, CODE_EXTENSIONS)
    print(f"\nCode regions ({'/'.join(sorted(CODE_EXTENSIONS))}): "
          f"{scanned} of {indexed} indexed bytes "
          f"({scanned / indexed * 100:.2f}%), "
          f"{scanned / len(data) * 100:.2f}% of the archive")

    if not args.summary:
        print(f"\n{'stage':<10} {'ext':>6} {'id':>6} {'start':>12} {'size':>10}")
        print("-" * 50)
        for r in iter_regions(index, exts, stages):
            print(f"{r.stage_name:<10} {r.ext:>6} {r.file_id:04x}   "
                  f"0x{r.start:08X} {r.size:>10}")


if __name__ == "__main__":
    main()
