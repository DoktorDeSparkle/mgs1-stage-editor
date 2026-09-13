#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Extractor
Extracts all files from Metal Gear Solid (PS1) STAGE.DIR archive.

The master TOC holds, per stage:
  - Stage name (8 bytes ASCII, null-padded/terminated)
  - Start block number (4 bytes uint32 LE), where block size = 0x800

Output, per stage directory ``stage_NNN_name/``:
  - every file, named from the dictionary where possible (see mgs_names)
  - data.cnf        the file list mgs_stage_recompile.py rebuilds from
  - _manifest.json  offsets, sizes and raw TOC bytes (used by --manifest and
                    by mgs_stage_diff.py)
  - _raw_stage.bin  the untouched stage block (used by --raw)
and at the top level stages.txt (stage order) and _master_manifest.json.

With --stage only the named stages are extracted.  stages.txt and
_master_manifest.json still list every stage (and are left alone if the
output directory already has them), so recompiling a partial extraction fails
on the missing directories instead of producing a partial STAGE.DIR.

With --dar every .dar is also unpacked into a ``NAME.dar.d/`` folder, which
the recompiler packs back in place of the .dar (see mgs_dar.resolve).

Usage:
  python3 mgs_stage_extract.py STAGE.DIR [output_directory]
      [--stage NAME[,NAME...]] [--dar] [--no-names] [--dict FILE]
"""

import argparse
import re
import sys
import os
import struct
import json
from pathlib import Path

import mgs_dar
from mgs_names import (C_TERMINATOR_LETTER, DEFAULT_DICTIONARY, REGION_SECTIONS,
                       Namer, ext_name, format_list_line, load_names)

SECTOR_SIZE = 0x800  # 2048 bytes - PSX CD-ROM sector size

STAGE_LIST_NAME = "stages.txt"
FILE_LIST_NAME = "data.cnf"


def get_extension(region: int, letter: int) -> str:
    """Extension for a TOC entry.

    The extension depends only on the letter byte; the region byte says where
    the file is loaded (see mgs_names).  The manifests keep calling the two
    bytes ``family`` and ``type`` so that existing extractions stay readable.
    """
    if letter == C_TERMINATOR_LETTER:
        return "cterm"
    return ext_name(letter)


def align_up(value: int, alignment: int) -> int:
    """Align value up to the given boundary."""
    return (value + alignment - 1) & ~(alignment - 1)


def read_toc_entries(data: bytes, toc_offset: int):
    """Read 8-byte TOC entries (for stage-internal TOCs).

    The TOC runs until an 8-byte zero terminator.  The c-family terminator
    (family='c', type=0xFF) marks the end of the *packed region*, not the end
    of the TOC -- normal file entries routinely follow it.
    """
    entries = []
    pos = toc_offset
    while pos + 8 <= len(data):
        raw = data[pos:pos + 8]
        if raw == b'\x00' * 8:
            break

        file_id = struct.unpack_from("<H", raw, 0)[0]
        family = raw[2]
        type_byte = raw[3]
        size_or_offset = struct.unpack_from("<I", raw, 4)[0]

        is_c_terminator = (family == 0x63 and type_byte == 0xFF)

        entry = {
            "file_id": file_id,
            "family": family,
            "type": type_byte,
            "size": size_or_offset,
            # Every family='c' entry is packed into the c-region, including
            # 'c','o' (.oar) -- its value is a relative offset, not a size.
            "is_c_family": (family == 0x63 and not is_c_terminator),
            "toc_offset": pos,
            "raw": raw.hex(),
        }
        if is_c_terminator:
            entry["is_c_terminator"] = True

        entries.append(entry)
        pos += 8

    return entries


def check_toc_order(entries):
    """Return None if the TOC follows ``(s|r|n)* c+ T s*``, else a description.

    That is the order on every retail stage, and the only one data.cnf can
    describe: the c-family terminator is implied by the end of the .cache
    section rather than listed.
    """
    seq = "".join("T" if e.get("is_c_terminator") else chr(e["family"])
                  for e in entries)
    if re.fullmatch(r"[srn]*c+Ts*", seq):
        return None
    return seq


def extract_stage_files(stage_data: bytes, stage_name: str, output_dir: Path,
                        stage_index: int, names=None, unpack_dars=False):
    """Extract files from a single stage's data block.

    Stage layout (verified against every stage of all six retail discs):

        [TOC][pad to 0x800]
        [files listed before the c-terminator, each 0x800-aligned]
        [c-family packed region, 0x800-aligned start, members 4-byte aligned]
        [pad to 0x800]
        [files listed after the c-terminator, each 0x800-aligned]

    TOC entry order is always ``s? r? n* c+ T s*``: the overlay .bin, .dar
    archives, the packed .cache files, then sound data.
    """
    if len(stage_data) < 8:
        print(f"  WARNING: Stage {stage_name} too small ({len(stage_data)} bytes)")
        return None

    header_word0 = struct.unpack_from("<H", stage_data, 0)[0]
    header_word1 = struct.unpack_from("<H", stage_data, 2)[0]

    entries = read_toc_entries(stage_data, 4)
    if not entries:
        print(f"  WARNING: No TOC entries in stage {stage_name}")
        return None

    toc_byte_size = 4 + (len(entries) + 1) * 8  # +1 for the 8-byte zero terminator
    data_start = align_up(toc_byte_size, SECTOR_SIZE)

    # Split the TOC at the c-family terminator.
    term_idx = next((i for i, e in enumerate(entries) if e.get("is_c_terminator")),
                    None)
    if term_idx is None:
        pre_entries, c_entries, post_entries = entries, [], []
        c_total = None
    else:
        pre_entries = [e for e in entries[:term_idx] if not e["is_c_family"]]
        c_entries = [e for e in entries[:term_idx] if e["is_c_family"]]
        post_entries = entries[term_idx + 1:]
        c_total = entries[term_idx]["size"]

    namer = Namer(names if names is not None else load_names(enabled=False),
                  hint=stage_name)
    list_lines = {}    # id(entry) -> data.cnf line
    manifest = {
        "stage_name": stage_name,
        "stage_index": stage_index,
        "header_word0": header_word0,
        "header_word1": header_word1,
        "entry_count": len(entries),
        "toc_raw": [e["raw"] for e in entries],
        "files": [],
    }

    # Name every entry in TOC order so duplicate suffixes are stable.
    filenames = {}
    for entry in entries:
        if entry.get("is_c_terminator"):
            continue
        filename, explicit, note = namer.name(entry["file_id"], entry["type"])
        filenames[id(entry)] = filename
        list_lines[id(entry)] = format_list_line(filename, entry["file_id"],
                                                 explicit, note)

    def write_file(filename, blob, expected):
        (output_dir / filename).write_bytes(blob)
        if len(blob) < expected:
            print(f"    WARNING: Truncated {filename} ({len(blob)} of {expected} bytes)")
            return False
        if unpack_dars and filename.endswith(".dar"):
            try:
                count = mgs_dar.unpack(blob, mgs_dar.folder_for(output_dir / filename),
                                       namer.names, filename,
                                       hint=stage_name)
                print(f"      unpacked {count} members")
            except mgs_dar.DarError as e:
                print(f"    WARNING: {filename} not unpacked: {e}")
        return True

    def emit_normal(entry, offset, post_c):
        """Write one sector-aligned normal file; return the next cursor."""
        file_size = entry["size"]
        filename = filenames[id(entry)]
        end = min(offset + file_size, len(stage_data))
        if offset <= len(stage_data):
            if write_file(filename, stage_data[offset:end], file_size):
                print(f"    {filename} ({file_size} bytes @ 0x{offset:X})")
        else:
            print(f"    WARNING: {filename} beyond data bounds")

        manifest["files"].append({
            "filename": filename,
            "file_id": entry["file_id"],
            "family": entry["family"],
            "type": entry["type"],
            "size": file_size,
            "offset": offset,
            "is_c_family": False,
            "post_c_family": post_c,
        })
        return align_up(offset + file_size, SECTOR_SIZE)

    current_offset = data_start

    # 1. Files preceding the c-family terminator
    for entry in pre_entries:
        current_offset = emit_normal(entry, current_offset, post_c=False)

    # 2. The packed c-family region
    bad_c_order = False
    if c_entries:
        c_base = current_offset
        for i, entry in enumerate(c_entries):
            rel_offset = entry["size"]  # relative offset, not a size
            abs_offset = c_base + rel_offset

            if i + 1 < len(c_entries):
                next_off = c_entries[i + 1]["size"]
            elif c_total is not None:
                next_off = c_total
            else:
                next_off = rel_offset
            file_size = next_off - rel_offset
            if file_size < 0:
                print(f"    WARNING: c-family offsets go backwards at "
                      f"{filenames[id(entry)]}; data.cnf cannot describe this stage")
                bad_c_order = True
                continue

            filename = filenames[id(entry)]
            end = min(abs_offset + file_size, len(stage_data))
            if abs_offset <= len(stage_data):
                if write_file(filename, stage_data[abs_offset:end], file_size):
                    print(f"    {filename} (c-family, {file_size} bytes @ 0x{abs_offset:X})")
            else:
                print(f"    WARNING: {filename} beyond data bounds")

            manifest["files"].append({
                "filename": filename,
                "file_id": entry["file_id"],
                "family": entry["family"],
                "type": entry["type"],
                "size": file_size,
                "offset": abs_offset,
                "is_c_family": True,
                "c_relative_offset": rel_offset,
            })

        if c_total is not None:
            manifest["c_family_total_size"] = c_total
            manifest["c_family_base_offset"] = c_base
            current_offset = align_up(c_base + c_total, SECTOR_SIZE)

    # 3. Files listed after the terminator resume past the packed region
    for entry in post_entries:
        current_offset = emit_normal(entry, current_offset, post_c=True)

    manifest["stage_size"] = align_up(current_offset, SECTOR_SIZE)

    with open(output_dir / "_manifest.json", "w") as f:
        json.dump(manifest, f, indent=2)

    # data.cnf -- the editable file list.  Refuse to write one that would
    # rebuild into something other than this stage.
    list_path = output_dir / FILE_LIST_NAME
    bad_order = check_toc_order(entries)
    if bad_order or bad_c_order:
        list_path.unlink(missing_ok=True)
        print(f"  WARNING: {stage_name}: TOC order {bad_order or '(c offsets)'} "
              f"can't be expressed as {FILE_LIST_NAME}; rebuild this stage "
              f"with --manifest or --raw")
    else:
        lines = [f"# {stage_name}: one file per line, in load order. "
                 f"id defaults to GV_StrCode(name)."]
        region = None
        for entry in entries:
            if entry.get("is_c_terminator"):
                continue
            if entry["family"] != region:
                region = entry["family"]
                lines.append(REGION_SECTIONS[chr(region)])
            lines.append(list_lines[id(entry)])
        list_path.write_text("\n".join(lines) + "\n")

    return manifest


def extract_stage_dir(stage_dir_path: str, output_base: str = ".",
                      names=None, unpack_dars=False, stages=None):
    """Extract stages and their files from STAGE.DIR.

    ``stages`` is an optional collection of stage names; None extracts all.
    """
    with open(stage_dir_path, "rb") as f:
        data = f.read()

    total_size = len(data)
    print(f"STAGE.DIR: {total_size} bytes ({total_size // SECTOR_SIZE} sectors)")
    if names is not None:
        print(f"Name dictionary: {len(names)} names"
              + (f" ({names.rejected} entries rejected: hash mismatch)"
                 if names.rejected else ""))

    # Read master header (4 bytes): the byte size of the master TOC entries
    master_header = struct.unpack_from("<I", data, 0)[0]
    print(f"Master header: 0x{master_header:08X}")

    # Read master TOC entries (12 bytes each: 8-byte name + 4-byte block)
    master_entries = []
    pos = 4

    while pos + 12 <= len(data):
        # Stop when we reach the first sector boundary (0x800)
        if pos >= SECTOR_SIZE:
            break

        name_bytes = data[pos:pos + 8]
        block_num = struct.unpack_from("<I", data, pos + 8)[0]

        # Stop if we hit all zeros (end of TOC)
        if name_bytes == b'\x00' * 8:
            break

        # Decode stage name (up to 8 bytes, null-terminated)
        stage_name = name_bytes.rstrip(b'\x00').decode('ascii', errors='replace')

        master_entries.append({
            "name": stage_name,
            "block": block_num,
            "offset": block_num * SECTOR_SIZE,
            "raw_name": name_bytes.hex(),
        })

        pos += 12

    print(f"Master TOC: {len(master_entries)} stage entries\n")

    if not master_entries:
        print("ERROR: No master TOC entries found!")
        sys.exit(1)

    if stages is not None:
        known = [e["name"] for e in master_entries]
        unknown = sorted(set(stages) - set(known))
        if unknown:
            print(f"ERROR: no stage named {', '.join(unknown)}. "
                  f"Stages: {' '.join(known)}")
            sys.exit(1)

    output_dir = Path(output_base)
    output_dir.mkdir(parents=True, exist_ok=True)

    master_manifest = {
        "source_file": os.path.basename(stage_dir_path),
        "source_size": total_size,
        "master_header": master_header,
        "stages": [],
    }
    stage_dirs = []

    # Extract each stage
    for idx, entry in enumerate(master_entries):
        stage_name = entry["name"]
        start_offset = entry["offset"]

        # Calculate size: from this block to next block (or end of file)
        if idx + 1 < len(master_entries):
            end_offset = master_entries[idx + 1]["offset"]
        else:
            end_offset = total_size

        stage_size = end_offset - start_offset

        master_manifest["stages"].append({
            "stage_name": stage_name,
            "stage_index": idx,
            "offset": start_offset,
            "size": stage_size,
            "block": entry["block"],
        })
        stage_dirs.append(f"stage_{idx:03d}_{stage_name}")
        if stages is not None and stage_name not in stages:
            continue

        print(f"[Stage {idx:3d}] {stage_name:8s} @ 0x{start_offset:08X} "
              f"(block {entry['block']}, {stage_size} bytes)")

        stage_dir = output_dir / f"stage_{idx:03d}_{stage_name}"
        stage_dir.mkdir(parents=True, exist_ok=True)

        # Slice out stage data
        stage_data = data[start_offset:end_offset]

        # Save raw stage blob
        (stage_dir / "_raw_stage.bin").write_bytes(stage_data)

        # Extract files within stage
        extract_stage_files(stage_data, stage_name, stage_dir, idx,
                            names=names, unpack_dars=unpack_dars)

    # Save master manifest and stage list.  A partial extraction into a tree
    # that already has them must not clobber a user-edited stage order.
    manifest_path = output_dir / "_master_manifest.json"
    list_path = output_dir / STAGE_LIST_NAME
    if stages is not None and (manifest_path.exists() or list_path.exists()):
        print(f"\nKept the existing {manifest_path.name} and {STAGE_LIST_NAME}")
    else:
        with open(manifest_path, "w") as f:
            json.dump(master_manifest, f, indent=2)
        list_path.write_text(
            "# Stage directories in archive order. The stage name written to the\n"
            "# TOC is the directory name without its stage_NNN_ prefix.\n"
            + "\n".join(stage_dirs) + "\n")

    extracted = len(master_entries) if stages is None else len(set(stages))
    print(f"\n{'=' * 60}")
    print(f"Extraction complete: {extracted} of {len(master_entries)} stages")
    print(f"Output: {output_dir.resolve()}")
    print(f"Master manifest: {manifest_path}")
    print(f"{'=' * 60}")


def main():
    parser = argparse.ArgumentParser(description="Extract every stage and file "
                                                 "from an MGS1 STAGE.DIR")
    parser.add_argument("stage_dir", help="Path to the STAGE.DIR file")
    parser.add_argument("output_dir", nargs="?", default=".",
                        help="Where to extract (default: .)")
    parser.add_argument("--stage", help="Only extract these stages "
                                        "(comma-separated names, e.g. s03a,d01a)")
    parser.add_argument("--dar", action="store_true",
                        help="Also unpack every .dar into a NAME.dar.d/ folder")
    parser.add_argument("--no-names", action="store_true",
                        help="Name files by hex id instead of the dictionary")
    parser.add_argument("--dict", default=DEFAULT_DICTIONARY,
                        help="Name dictionary (default: names/joydict.txt)")
    args = parser.parse_args()

    if not os.path.isfile(args.stage_dir):
        print(f"ERROR: File not found: {args.stage_dir}")
        sys.exit(1)

    names = load_names(args.dict, enabled=not args.no_names)
    if not args.no_names and not len(names):
        print("Note: no name dictionary, files will be named by hex id. "
              "Run mgs_fetch_names.py to build names/joydict.txt.")
    stages = set(args.stage.split(",")) if args.stage else None
    extract_stage_dir(args.stage_dir, args.output_dir, names=names,
                      unpack_dars=args.dar, stages=stages)


if __name__ == "__main__":
    main()
