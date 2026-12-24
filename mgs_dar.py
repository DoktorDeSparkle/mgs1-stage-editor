#!/usr/bin/env python3
"""
MGS1 PSX .dar archive unpacker / packer.

A .dar is the payload of a .nocache or .resident STAGE.DIR entry.  It has no
header: members are laid back to back until the end of the file, each one

    u16  id      GV_StrCode of the basename
    u16  ext     extension letter (high byte always 0)
    u32  size    member size in bytes
    ...  data    no alignment between members

(src/libfs/datacnf.h DARFILE_TAG, walked by LoadDataArchives in stageld.c).
Ported from mgs1-scripts StageDirTools/extractDar.py and assmembleDar.py,
which read the same 8-byte headers as an opaque 4-byte "name".

An unpacked folder holds the members plus ``_dar.txt``, the member order in
the same file-list syntax as a stage's data.cnf (see mgs_names).  The first
line records the SHA-1 of the archive it came from, which lets a rebuild tell
whether the folder or the .dar was edited (see ``resolve``).

Folders written by the old extractDar.py (``001-0070abcd.pcx`` with no
_dar.txt) are still accepted by ``pack``.

Usage:
  python3 mgs_dar.py unpack ARCHIVE.dar [OUT_DIR] [--no-names] [--dict FILE]
  python3 mgs_dar.py pack   DIR [ARCHIVE.dar]
"""

import argparse
import hashlib
import re
import struct
import sys
from pathlib import Path

from mgs_names import (FileListError, Namer, format_list_line, load_names,
                       parse_list_line, DEFAULT_DICTIONARY)

LIST_NAME = "_dar.txt"
FOLDER_SUFFIX = ".d"
_SOURCE_LINE = re.compile(r"#\s*source-sha1\s+([0-9a-f]{40})")
_LEGACY_NAME = re.compile(r"(\d+)-([0-9a-fA-F]{8})\.\w+")


class DarError(ValueError):
    pass


def sha1(data):
    return hashlib.sha1(data).hexdigest()


def folder_for(dar_path):
    """The unpacked folder that belongs to a .dar: ``0000.dar`` -> ``0000.dar.d``."""
    dar_path = Path(dar_path)
    return dar_path.with_name(dar_path.name + FOLDER_SUFFIX)


def parse(data: bytes):
    """Split a .dar into [(id, ext_letter, bytes)].  Refuses anything malformed.

    A clean archive ends exactly on a member boundary.  The game stops at the
    first header that would overrun, so trailing bytes are not "ignorable":
    they mean this is not a .dar or it has been damaged.
    """
    members = []
    pos = 0
    while pos < len(data):
        if pos + 8 > len(data):
            raise DarError(f"{len(data) - pos} trailing bytes at 0x{pos:X}")
        file_id, letter, high, size = struct.unpack_from("<HBBI", data, pos)
        if high != 0:
            raise DarError(f"member at 0x{pos:X}: ext high byte is 0x{high:02X}, "
                           f"expected 0")
        if size == 0:
            raise DarError(f"member at 0x{pos:X}: size 0 (the loader rejects it)")
        if pos + 8 + size > len(data):
            raise DarError(f"member at 0x{pos:X}: size {size} runs past the end")
        members.append((file_id, letter, data[pos + 8:pos + 8 + size]))
        pos += 8 + size
    return members


def build(members) -> bytes:
    out = bytearray()
    for file_id, letter, data in members:
        if not data:
            raise DarError(f"member {file_id:04x}.{chr(letter)} is empty "
                           f"(the loader rejects size 0)")
        out += struct.pack("<HBBI", file_id, letter, 0, len(data))
        out += data
    return bytes(out)


def unpack(data: bytes, out_dir, names, source_name="", hint=""):
    """Write a .dar's members and _dar.txt into out_dir.  Returns member count."""
    members = parse(data)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    namer = Namer(names, hint)
    lines = [f"# source-sha1 {sha1(data)}",
             f"# members of {source_name or 'this .dar'}, in archive order"]
    for file_id, letter, member in members:
        filename, explicit, note = namer.name(file_id, letter)
        (out_dir / filename).write_bytes(member)
        lines.append(format_list_line(filename, file_id, explicit, note))
    (out_dir / LIST_NAME).write_text("\n".join(lines) + "\n")
    return len(members)


def _legacy_members(folder):
    """Members of a folder written by mgs1-scripts extractDar.py."""
    members, strays = [], []
    for path in folder.iterdir():
        if path.name.startswith("."):
            continue
        m = _LEGACY_NAME.fullmatch(path.name)
        if not m:
            strays.append(path.name)
            continue
        # extractDar.py wrote the 8-byte header's first 4 bytes reversed.
        head = bytes.fromhex(m.group(2))[::-1]
        file_id, letter, high = struct.unpack("<HBB", head)
        if high != 0:
            raise DarError(f"{path}: ext high byte 0x{high:02X}, expected 0")
        members.append((int(m.group(1)), file_id, letter, path.read_bytes()))
    if strays:
        raise DarError(f"{folder}: no {LIST_NAME}, and these files don't match "
                       f"the extractDar.py naming: {', '.join(sorted(strays))}")
    if not members:
        raise DarError(f"{folder}: no {LIST_NAME} and no members")
    members.sort()
    return [(i, l, d) for _, i, l, d in members]


def read_folder(folder):
    """Return (members, source_sha1 or None) for an unpacked folder."""
    folder = Path(folder)
    list_path = folder / LIST_NAME
    if not list_path.exists():
        return _legacy_members(folder), None

    source = None
    members = []
    listed = set()
    for lineno, line in enumerate(list_path.read_text().splitlines(), 1):
        m = _SOURCE_LINE.fullmatch(line.strip())
        if m:
            source = m.group(1)
            continue
        where = f"{list_path}:{lineno}"
        entry = parse_list_line(line, where)
        if entry is None:
            continue
        filename, file_id, letter = entry
        path = folder / filename
        if not path.is_file():
            raise DarError(f"{where}: {filename} is listed but missing")
        if filename.casefold() in listed:
            raise DarError(f"{where}: {filename} is listed twice (names are "
                           f"compared ignoring case)")
        listed.add(filename.casefold())
        members.append((file_id, letter, path.read_bytes()))

    unlisted = sorted(p.name for p in folder.iterdir()
                      if p.is_file() and not p.name.startswith(".")
                      and p.name != LIST_NAME and p.name.casefold() not in listed)
    if unlisted:
        raise DarError(f"{folder}: files not in {LIST_NAME} (add or delete them): "
                       f"{', '.join(unlisted)}")
    return members, source


def resolve(dar_path):
    """Return the bytes a .dar entry should be rebuilt with, and where they came from.

    With no unpacked folder the .dar is used as is.  With one, the folder is
    packed and compared against both the .dar on disk and the archive it was
    unpacked from:

        .dar unchanged, folder edited   -> packed folder
        folder unchanged, .dar edited   -> .dar on disk
        both edited                     -> refuse; neither can win silently
    """
    dar_path = Path(dar_path)
    folder = folder_for(dar_path)
    if not folder.is_dir():
        return dar_path.read_bytes(), "file"

    members, source = read_folder(folder)
    packed = build(members)
    if not dar_path.exists():
        return packed, "folder"

    on_disk = dar_path.read_bytes()
    if on_disk == packed:
        return packed, "folder"
    if source is not None:
        if sha1(on_disk) == source:
            return packed, "folder"
        if sha1(packed) == source:
            return on_disk, "file"
    raise DarError(
        f"{dar_path} and {folder} both differ from the archive they were "
        f"extracted from, so it is unclear which edit to keep. Delete the one "
        f"you don't want (the .dar, or the folder).")


def cmd_unpack(args):
    dar_path = Path(args.archive)
    out_dir = Path(args.out_dir) if args.out_dir else folder_for(dar_path)
    names = load_names(args.dict, enabled=not args.no_names)
    count = unpack(dar_path.read_bytes(), out_dir, names, dar_path.name)
    print(f"Unpacked {count} members from {dar_path} -> {out_dir}")


def cmd_pack(args):
    folder = Path(args.dir)
    members, _ = read_folder(folder)
    out = Path(args.archive) if args.archive else (
        folder.with_name(folder.name[:-len(FOLDER_SUFFIX)])
        if folder.name.endswith(FOLDER_SUFFIX) else folder.with_suffix(".dar"))
    out.write_bytes(build(members))
    print(f"Packed {len(members)} members from {folder} -> {out}")


def main():
    parser = argparse.ArgumentParser(description="MGS1 .dar unpack / pack")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("unpack", help="extract members and _dar.txt")
    p.add_argument("archive")
    p.add_argument("out_dir", nargs="?", help="default: ARCHIVE.dar.d")
    p.add_argument("--no-names", action="store_true",
                   help="name members by hex id instead of the dictionary")
    p.add_argument("--dict", default=DEFAULT_DICTIONARY,
                   help="name dictionary (default: names/joydict.txt)")

    p = sub.add_parser("pack", help="rebuild a .dar from an unpacked folder")
    p.add_argument("dir")
    p.add_argument("archive", nargs="?",
                   help="default: the folder name without .d")

    args = parser.parse_args()
    try:
        if args.cmd == "unpack":
            cmd_unpack(args)
        else:
            cmd_pack(args)
    except (DarError, FileListError, OSError) as e:
        sys.exit(f"ERROR: {e}")


if __name__ == "__main__":
    main()
