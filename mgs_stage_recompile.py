#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Recompiler
Rebuilds a STAGE.DIR archive from previously extracted files.

Three ways to build each stage:

  list      (default)  stages.txt + each stage's data.cnf.  The TOC is generated
                       from the file lists alone, so files and stages can be
                       added, removed, renamed and reordered by editing text.
                       Unpacked NAME.dar.d/ folders are packed back in.
  --manifest           _manifest.json: the original raw TOC entries with sizes
                       and offsets updated.  For extractions made before
                       data.cnf existed.
  --raw                _raw_stage.bin blobs, untouched.

Usage:
  python3 mgs_stage_recompile.py <input_directory> [output_STAGE.DIR]
      [--raw | --manifest]
"""

import argparse
import re
import sys
import os
import struct
import json
from pathlib import Path

import mgs_dar
from mgs_names import (FileListError, REGION_BY_SECTION, REGION_SECTIONS,
                       parse_list_line)

SECTOR_SIZE = 0x800
STAGE_LIST_NAME = "stages.txt"
FILE_LIST_NAME = "data.cnf"
STAGE_DIR_PREFIX = re.compile(r"stage_\d{3}_(.+)")
EXTRACTION_FILES = {"_manifest.json", "_raw_stage.bin", FILE_LIST_NAME}

# What each load region can hold (src/libfs/stageld.c).  .sound entries are
# dispatched on their letter and anything else is silently not loaded; .resident
# and .nocache entries are always walked as .dar archives.
REGION_EXTENSIONS = {
    "s": {"bin", "wvx", "efx", "mdx"},
    "r": {"dar"},
    "n": {"dar"},
}
MAX_TOC_SECTORS = 0xFF          # DATACNF.version counts TOC sectors in a u8
MAX_STAGE_SECTORS = 0xFFFF      # DATACNF.size is a u16
MAX_STAGES = (SECTOR_SIZE - 4) // 12


class StageBuildError(ValueError):
    pass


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
        if fname.endswith(".dar") and mgs_dar.folder_for(fpath).is_dir():
            file_datas.append(mgs_dar.resolve(fpath)[0])
        elif fpath.exists():
            file_datas.append(fpath.read_bytes())
        else:
            raise StageBuildError(f"{fpath} is in _manifest.json but missing")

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


def read_file_list(stage_dir: Path):
    """Parse a stage's data.cnf into [(region, filename, id, letter, where)]."""
    list_path = stage_dir / FILE_LIST_NAME
    if not list_path.exists():
        raise StageBuildError(f"{list_path} not found (rebuild this extraction "
                              f"with --manifest or --raw, or re-extract)")
    entries = []
    region = None
    for lineno, line in enumerate(list_path.read_text().splitlines(), 1):
        where = f"{list_path}:{lineno}"
        text = line.split("#", 1)[0].strip()
        if text.startswith("."):
            if text not in REGION_BY_SECTION:
                raise StageBuildError(f"{where}: unknown section '{text}' (expected "
                                      f"{', '.join(REGION_SECTIONS.values())})")
            region = REGION_BY_SECTION[text]
            continue
        entry = parse_list_line(line, where)
        if entry is None:
            continue
        if region is None:
            raise StageBuildError(f"{where}: file listed before any section")
        entries.append((region, *entry, where))
    return entries


def validate_file_list(stage_dir: Path, entries):
    """Refuse file lists the game would mis-load, before any bytes are built."""
    order = "".join(e[0] for e in entries)
    if not re.fullmatch(r"[srn]*c+s*", order):
        runs = re.sub(r"(.)\1+", r"\1+", order)
        raise StageBuildError(
            f"{stage_dir / FILE_LIST_NAME}: sections must run .sound/.resident/"
            f".nocache, then one .cache block, then .sound (every retail stage "
            f"does); got region order {runs}")

    seen_files = set()
    seen_cache = {}
    for region, filename, file_id, letter, where in entries:
        ext = filename.rsplit(".", 1)[1]
        allowed = REGION_EXTENSIONS.get(region)
        if allowed is not None and ext not in allowed:
            raise StageBuildError(f"{where}: .{ext} can't go in "
                                  f"{REGION_SECTIONS[region]} (allowed: "
                                  f"{', '.join(sorted(allowed))})")
        if region == "c" and ext == "dar":
            raise StageBuildError(f"{where}: .dar can't go in .cache")
        if filename.casefold() in seen_files:
            raise StageBuildError(f"{where}: {filename} is listed twice (names "
                                  f"are compared ignoring case)")
        seen_files.add(filename.casefold())
        if region == "c":
            key = (file_id, letter)
            if key in seen_cache:
                raise StageBuildError(
                    f"{where}: {filename} has the same id ({file_id:04x}) and "
                    f"extension as {seen_cache[key]}; the game's cache would "
                    f"only ever find one of them")
            seen_cache[key] = filename
        path = stage_dir / filename
        if not path.is_file() and not (filename.endswith(".dar")
                                       and mgs_dar.folder_for(path).is_dir()):
            raise StageBuildError(f"{where}: {filename} is listed but missing")

    # *.bak are backups left by in-place patchers (mgs1-scripts patchOverlays.py)
    dar_folders = {f + mgs_dar.FOLDER_SUFFIX for f in seen_files if f.endswith(".dar")}
    unlisted = sorted(
        p.name for p in stage_dir.iterdir()
        if not p.name.startswith(".") and not p.name.endswith(".bak")
        and p.name not in EXTRACTION_FILES
        and p.name.casefold() not in seen_files
        and p.name.casefold() not in dar_folders)
    if unlisted:
        raise StageBuildError(f"{stage_dir}: not listed in {FILE_LIST_NAME} "
                              f"(add them or delete them): {', '.join(unlisted)}")


def build_stage_from_list(stage_dir: Path):
    """Build one stage from its data.cnf.  Returns (blob, number of dars packed)."""
    entries = read_file_list(stage_dir)
    validate_file_list(stage_dir, entries)

    toc_entries = len(entries) + 2      # + c-family terminator + zero terminator
    toc_sectors = align_up(4 + toc_entries * 8, SECTOR_SIZE) // SECTOR_SIZE
    if toc_sectors > MAX_TOC_SECTORS:
        raise StageBuildError(f"{stage_dir}: {len(entries)} files need a "
                              f"{toc_sectors}-sector TOC (max {MAX_TOC_SECTORS})")

    data_region = bytearray()
    toc = bytearray()
    c_base = None
    packed_dars = 0

    for i, (region, filename, file_id, letter, where) in enumerate(entries):
        path = stage_dir / filename
        if filename.endswith(".dar"):
            try:
                blob, source = mgs_dar.resolve(path)
            except mgs_dar.DarError as e:
                raise StageBuildError(f"{where}: {e}") from None
            packed_dars += source == "folder"
        else:
            blob = path.read_bytes()
        if not blob:
            raise StageBuildError(f"{where}: {filename} is empty (no retail "
                                  f"stage has an empty file; the loader's "
                                  f"handling of one is unverified)")

        if region == "c":
            if c_base is None:
                c_base = len(data_region)
            value = len(data_region) - c_base
            data_region.extend(blob)
            pad_to_alignment(data_region, 4)
        else:
            value = len(blob)
            data_region.extend(blob)
            pad_to_alignment(data_region, SECTOR_SIZE)
        toc.extend(struct.pack("<HBBI", file_id, ord(region), letter, value))

        if region == "c" and (i + 1 == len(entries) or entries[i + 1][0] != "c"):
            c_total = len(data_region) - c_base
            toc.extend(struct.pack("<HBBI", 0, ord("c"), 0xFF, c_total))
            pad_to_alignment(data_region, SECTOR_SIZE)

    toc.extend(b"\x00" * 8)
    stage_sectors = toc_sectors + len(data_region) // SECTOR_SIZE
    if stage_sectors > MAX_STAGE_SECTORS:
        raise StageBuildError(f"{stage_dir}: {stage_sectors} sectors "
                              f"(max {MAX_STAGE_SECTORS})")

    # DATACNF header: version byte = number of TOC sectors, pad, u16 sectors
    blob = bytearray(struct.pack("<BBH", toc_sectors, 0, stage_sectors))
    blob.extend(toc)
    pad_to_alignment(blob, SECTOR_SIZE)
    assert len(blob) == toc_sectors * SECTOR_SIZE
    blob.extend(data_region)
    return bytes(blob), packed_dars


def read_stage_list(input_path: Path):
    """Return [(stage_name, stage_dir)] from stages.txt."""
    list_path = input_path / STAGE_LIST_NAME
    stages = []
    names = {}
    for lineno, line in enumerate(list_path.read_text().splitlines(), 1):
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        where = f"{list_path}:{lineno}"
        stage_dir = input_path / text
        if not stage_dir.is_dir():
            raise StageBuildError(f"{where}: directory {stage_dir} not found")
        m = STAGE_DIR_PREFIX.fullmatch(text)
        name = m.group(1) if m else text
        try:
            encoded = name.encode("ascii")
        except UnicodeEncodeError:
            raise StageBuildError(f"{where}: stage name '{name}' is not ASCII") from None
        if not encoded or len(encoded) > 8:
            raise StageBuildError(f"{where}: stage name '{name}' must be 1-8 characters")
        if name in names:
            raise StageBuildError(f"{where}: stage name '{name}' repeats "
                                  f"{names[name]}; the game would only find the first")
        names[name] = where
        stages.append((name, stage_dir))
    if not stages:
        raise StageBuildError(f"{list_path}: no stages listed")
    if len(stages) > MAX_STAGES:
        raise StageBuildError(f"{list_path}: {len(stages)} stages, but the master "
                              f"TOC sector holds at most {MAX_STAGES}")
    return stages


def build_stage_from_raw(stage_dir: Path) -> bytes:
    """Use the raw stage blob directly."""
    raw_path = stage_dir / "_raw_stage.bin"
    if not raw_path.exists():
        raise StageBuildError(f"{raw_path} not found (was this stage extracted?)")
    data = raw_path.read_bytes()
    # Ensure sector alignment
    aligned_size = align_up(len(data), SECTOR_SIZE)
    if aligned_size > len(data):
        data = data + b'\x00' * (aligned_size - len(data))
    return data


def recompile_stage_dir(input_dir: str, output_path: str = "./STAGE.DIR",
                        use_raw: bool = False, mode: str = None):
    """Recompile a STAGE.DIR from an extracted directory.

    ``mode`` is "list", "manifest" or "raw"; by default "raw" if use_raw is
    set, else "list" when stages.txt exists and "manifest" otherwise.
    """
    input_path = Path(input_dir)
    if mode is None:
        mode = ("raw" if use_raw else
                "list" if (input_path / STAGE_LIST_NAME).exists() else "manifest")

    master = {}
    master_manifest_path = input_path / "_master_manifest.json"
    if master_manifest_path.exists():
        with open(master_manifest_path) as f:
            master = json.load(f)

    if mode == "list":
        stage_list = read_stage_list(input_path)
        listed = {d.name for _, d in stage_list}
        unlisted = sorted(p.name for p in input_path.iterdir()
                          if p.is_dir() and STAGE_DIR_PREFIX.fullmatch(p.name)
                          and p.name not in listed)
    else:
        if not master:
            print(f"ERROR: Master manifest not found: {master_manifest_path}")
            print("  Run mgs_stage_extract.py first to produce the manifests.")
            sys.exit(1)
        stage_list = [(st["stage_name"],
                       input_path / f"stage_{st['stage_index']:03d}_{st['stage_name']}")
                      for st in master["stages"]]
        unlisted = []

    print(f"Recompiling STAGE.DIR with {len(stage_list)} stages")
    print(f"Mode: {dict(list='LIST (stages.txt + data.cnf)', manifest='MANIFEST (_manifest.json + individual files)', raw='RAW (using _raw_stage.bin blobs)')[mode]}")
    if unlisted:
        print(f"  Not in {STAGE_LIST_NAME}, skipped: {', '.join(unlisted)}")

    # Step 1: Build all stage blobs
    stage_blobs = []
    stages = []
    total_packed = 0
    for stage_name, stage_dir in stage_list:
        print(f"  Building stage: {stage_name:8s}...", end=" ")

        if mode == "list":
            blob, packed = build_stage_from_list(stage_dir)
            total_packed += packed
        elif mode == "raw":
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
        stages.append({"stage_name": stage_name})
        print(f"{len(blob)} bytes" + (f", {packed} .dar packed from folders"
                                      if mode == "list" and packed else ""))

    # Step 2: Build master TOC (12-byte entries: name + padding + block)
    master_toc = bytearray()

    # Master header (4 bytes): byte size of the 12-byte stage entries.
    if len(stages) > MAX_STAGES:
        raise StageBuildError(f"{len(stages)} stages, max {MAX_STAGES}")
    master_header = len(stages) * 12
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
    parser = argparse.ArgumentParser(description="Rebuild STAGE.DIR from an "
                                                 "extracted directory")
    parser.add_argument("input_dir", help="Directory made by mgs_stage_extract.py")
    parser.add_argument("--overlay", action="append", default=[], metavar="DIR",
                        help="Folder mirroring the extraction's layout whose "
                             "files replace the extracted ones (repeatable, "
                             "later wins); the extraction is left untouched. "
                             "See mgs_stage_overlay.py")
    parser.add_argument("output", nargs="?", default="./STAGE_recompiled.DIR",
                        help="Output file (default: ./STAGE_recompiled.DIR)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--raw", action="store_true",
                       help="Use _raw_stage.bin blobs instead of individual files")
    group.add_argument("--manifest", action="store_true",
                       help="Rebuild from _manifest.json raw TOC entries")
    args = parser.parse_args()

    if not os.path.isdir(args.input_dir):
        print(f"ERROR: Directory not found: {args.input_dir}")
        sys.exit(1)

    mode = "raw" if args.raw else "manifest" if args.manifest else None
    if args.overlay and mode in ("raw", "manifest"):
        print("ERROR: --overlay only works with the default list mode")
        sys.exit(1)
    tree = None
    try:
        source = args.input_dir
        if args.overlay:
            import mgs_stage_overlay
            tree, replaced = mgs_stage_overlay.apply_overlays(
                Path(args.input_dir), args.overlay)
            source = str(tree)
            print(f"Overlay: {len(replaced)} file(s) replace the extraction")
            for r in replaced:
                print(f"  {r}")
        recompile_stage_dir(source, args.output, mode=mode)
    except (StageBuildError, FileListError, mgs_dar.DarError,
            mgs_stage_overlay.OverlayError if args.overlay else ()) as e:
        print(f"\nERROR: {e}")
        print("Nothing was written.")
        sys.exit(1)
    finally:
        if tree is not None:
            import shutil
            shutil.rmtree(tree, ignore_errors=True)


if __name__ == "__main__":
    main()
