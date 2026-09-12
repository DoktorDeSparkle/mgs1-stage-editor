#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Extractor (Fixed for block-based TOC format)
Extracts all files from Metal Gear Solid (PS1) STAGE.DIR archive.

This version handles the format where the master TOC contains:
  - Stage name (8 bytes ASCII, null-padded/terminated)
  - Start block number (4 bytes uint32 LE), where block size = 0x800

Usage:
  python3 mgs_stage_extract.py <STAGE.DIR> [output_directory]
"""

import sys
import os
import struct
import json
from pathlib import Path

SECTOR_SIZE = 0x800  # 2048 bytes - PSX CD-ROM sector size

# Extension mapping based on psxspx documentation
EXTENSION_MAP = {
    # Stage/Script files
    (0x73, 0x62): "sb",    # 's','b' - stage binary (MIPS code)
    (0x73, 0x65): "se",    # 's','e' - sound effects
    (0x73, 0x77): "sw",    # 's','w' - wave archive
    (0x73, 0x67): "sgt",   # 's','g' - stage sound data
    (0x73, 0x6D): "mt3",   # 's','m' - sound/music nested archives

    # DAR texture/model archives
    (0x64, 0x61): "dar",   # 'd','a' - DAR texture/model archive
    (0x64, 0x00): "dar",
    (0x6E, 0x64): "dar",   # 'n','d' - texture archive with PCX
    (0x6E, 0x00): "dar",
    (0x72, 0x64): "dar",   # 'r','d' - misc archive (rdar)

    # Textures
    (0x70, 0x63): "pcx",   # 'p','c' - PCX bitmap
    (0x70, 0x00): "pcx",

    # 3D Models & Animations
    (0x6B, 0x6D): "kmd",   # 'k','m' - KMD 3D model
    (0x6B, 0x00): "kmd",
    (0x6F, 0x61): "oar",   # 'o','a' - OAR animation archive
    (0x6F, 0x00): "oar",
    (0x7A, 0x6D): "zmd",   # 'z','m' - ZMD animation data
    (0x7A, 0x00): "zmd",

    # Scripts & Effects
    (0x67, 0x63): "gcx",   # 'g','c' - GCX compiled script
    (0x67, 0x00): "gcx",
    (0x65, 0x66): "efx",   # 'e','f' - EFX effects
    (0x65, 0x00): "efx",
    (0x68, 0x7A): "hzm",   # 'h','z' - HZM hazard/collision
    (0x68, 0x00): "hzm",
    (0x6C, 0x69): "lit",   # 'l','i' - LIT lighting
    (0x6C, 0x00): "lit",
    (0x77, 0x76): "wvx",   # 'w','v' - WVX wave effects
    (0x77, 0x00): "wvx",

    # Archives
    (0x72, 0x61): "rar",   # 'r','a' - RAR misc archive
    (0x72, 0x70): "rpk",   # 'r','p' - RPK resource pack
    (0x72, 0x00): "rar",

    # C-family files (packed with offsets, not sizes)
    # These use family='c' (0x63) with various type bytes
    (0x63, 0x63): "con",   # 'c','c' - generic/variable format
    (0x63, 0x67): "gcx",   # 'c','g' - bytecode functions
    (0x63, 0x68): "hzm",   # 'c','h' - unknown format
    (0x63, 0x69): "img",   # 'c','i' - generic format
    (0x63, 0x6B): "kmd",   # 'c','k' - model files (pat_xxx)
    (0x63, 0x6C): "lit",   # 'c','l' - lights data
    (0x63, 0x6F): "oar",   # 'c','o' - OARa format (packed, like every c-family type)
    (0x63, 0x70): "pcc",   # 'c','p' - PCX bitmap (packed)
    (0x63, 0x72): "rar",   # 'c','r' - sNRJ1F format
    (0x63, 0x73): "sgt",   # 'c','s' - generic format
    (0x63, 0x7A): "zmd",   # 'c','z' - KMDa format
    (0x63, 0x00): "con",   # fallback for unknown c-family

    # Other
    (0x62, 0x69): "bin",   # 'b','i' - BIN binary data
    (0x62, 0x00): "bin",
    (0x69, 0x6D): "img",   # 'i','m' - IMG image
    (0x69, 0x00): "img",
    (0x6D, 0x74): "mt3",   # 'm','t' - MT3 data
}


def get_extension(family: int, type_byte: int) -> str:
    """Determine file extension from family and type bytes."""
    key = (family, type_byte)
    if key in EXTENSION_MAP:
        return EXTENSION_MAP[key]
    if (family, 0x00) in EXTENSION_MAP:
        return EXTENSION_MAP[(family, 0x00)]
    if 0x20 < family < 0x7F:
        fc = chr(family)
        if 0x20 < type_byte < 0x7F:
            return f"{fc}{chr(type_byte)}"
        elif type_byte == 0:
            return fc
        else:
            return f"{fc}{type_byte:02x}"
    return f"dat_{family:02x}_{type_byte:02x}"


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


def extract_stage_files(stage_data: bytes, stage_name: str, output_dir: Path,
                        stage_index: int):
    """Extract files from a single stage's data block.

    Stage layout (verified against every stage of usa-d1 / jpn-d1):

        [TOC][pad to 0x800]
        [normal files listed before the c-terminator, each 0x800-aligned]
        [c-family packed region, 0x800-aligned start, members 4-byte aligned]
        [pad to 0x800]
        [normal files listed after the c-terminator, each 0x800-aligned]

    TOC entry order is always ``n+ c+ T n*`` -- normal entries are never
    interleaved among the packed ones.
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

    ext_counts = {}
    manifest = {
        "stage_name": stage_name,
        "stage_index": stage_index,
        "header_word0": header_word0,
        "header_word1": header_word1,
        "entry_count": len(entries),
        "toc_raw": [e["raw"] for e in entries],
        "files": [],
    }

    def next_filename(entry):
        ext = get_extension(entry["family"], entry["type"])
        ext_counts[ext] = ext_counts.get(ext, 0) + 1
        count = ext_counts[ext]
        suffix = f"_{count - 1}" if count > 1 else ""
        return f"{entry['file_id']:04x}{suffix}.{ext}"

    def emit_normal(entry, offset, post_c):
        """Write one sector-aligned normal file; return the next cursor."""
        file_size = entry["size"]
        if file_size == 0:
            manifest["files"].append({
                "filename": None,
                "file_id": entry["file_id"],
                "family": entry["family"],
                "type": entry["type"],
                "size": 0,
                "offset": offset,
                "is_c_family": False,
                "post_c_family": post_c,
            })
            return offset

        filename = next_filename(entry)
        end = min(offset + file_size, len(stage_data))
        if offset < len(stage_data):
            (output_dir / filename).write_bytes(stage_data[offset:end])
            if end < offset + file_size:
                print(f"    WARNING: Truncated {filename} "
                      f"({end - offset} of {file_size} bytes)")
            else:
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

    # 1. Normal files preceding the c-family terminator
    for entry in pre_entries:
        current_offset = emit_normal(entry, current_offset, post_c=False)

    # 2. The packed c-family region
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
            if file_size <= 0:
                continue

            filename = next_filename(entry)
            end = min(abs_offset + file_size, len(stage_data))
            if abs_offset < len(stage_data):
                (output_dir / filename).write_bytes(stage_data[abs_offset:end])
                if end < abs_offset + file_size:
                    print(f"    WARNING: Truncated {filename} "
                          f"({end - abs_offset} of {file_size} bytes)")
                else:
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

    # 3. Normal files listed after the terminator resume past the packed region
    for entry in post_entries:
        current_offset = emit_normal(entry, current_offset, post_c=True)

    manifest["stage_size"] = align_up(current_offset, SECTOR_SIZE)

    with open(output_dir / "_manifest.json", "w") as f:
        json.dump(manifest, f, indent=2)

    return manifest


def extract_stage_dir(stage_dir_path: str, output_base: str = "."):
    """Extract all stages and their files from STAGE.DIR."""
    with open(stage_dir_path, "rb") as f:
        data = f.read()

    total_size = len(data)
    print(f"STAGE.DIR: {total_size} bytes ({total_size // SECTOR_SIZE} sectors)")

    # Read master header (4 bytes)
    master_header = struct.unpack_from("<I", data, 0)[0]
    print(f"Master header: 0x{master_header:08X}")

    # Read master TOC entries (12 bytes each: 4-byte name + 4-byte padding + 4-byte block)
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

    output_dir = Path(output_base)
    output_dir.mkdir(parents=True, exist_ok=True)

    master_manifest = {
        "source_file": os.path.basename(stage_dir_path),
        "source_size": total_size,
        "master_header": master_header,
        "stages": [],
    }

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

        print(f"[Stage {idx:3d}] {stage_name:8s} @ 0x{start_offset:08X} "
              f"(block {entry['block']}, {stage_size} bytes)")

        stage_dir = output_dir / f"stage_{idx:03d}_{stage_name}"
        stage_dir.mkdir(parents=True, exist_ok=True)

        # Slice out stage data
        stage_data = data[start_offset:end_offset]

        # Save raw stage blob
        (stage_dir / "_raw_stage.bin").write_bytes(stage_data)

        # Extract files within stage
        extract_stage_files(stage_data, stage_name, stage_dir, idx)

        master_manifest["stages"].append({
            "stage_name": stage_name,
            "stage_index": idx,
            "offset": start_offset,
            "size": stage_size,
            "block": entry["block"],
        })

    # Save master manifest
    manifest_path = output_dir / "_master_manifest.json"
    with open(manifest_path, "w") as f:
        json.dump(master_manifest, f, indent=2)

    print(f"\n{'=' * 60}")
    print(f"Extraction complete: {len(master_entries)} stages")
    print(f"Output: {output_dir.resolve()}")
    print(f"Master manifest: {manifest_path}")
    print(f"{'=' * 60}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <STAGE.DIR> [output_directory]")
        print(f"  STAGE.DIR        - Path to the STAGE.DIR file")
        print(f"  output_directory - Where to extract (default: .)")
        sys.exit(1)

    stage_dir_path = sys.argv[1]
    output_dir = sys.argv[2] if len(sys.argv) > 2 else "."

    if not os.path.isfile(stage_dir_path):
        print(f"ERROR: File not found: {stage_dir_path}")
        sys.exit(1)

    extract_stage_dir(stage_dir_path, output_dir)


if __name__ == "__main__":
    main()
