#!/usr/bin/env python3
"""
MGS1 PSX STAGE.DIR Reference Scanner

One place that knows how STAGE.DIR points at the other game archives.  GCL
bytecode embeds these references, so every scan runs over the .bin / .gcx
regions located by mgs_stage_index rather than over the whole 70 MB file.

Reference formats
-----------------
RADIO (-> RADIO.DAT), 8 bytes::

    01 <freq BE16> 0A <span> <byte offset BE24>          # USA / JPN
    01 <freq BE16> 0A <2 bytes> <block BE16>             # Integral

  ``span`` is ceil((offset % 0x800 + call_size) / 0x800) - 1, i.e. how many
  extra sectors past the first the game must read to pull in the whole call.

DEMO (-> DEMO.DAT), 12 bytes::

    50 73 06 0A <byte offset BE32> 50 70 04 08

  0xFFFFFFFF is a null reference and is left alone.

VOX (-> VOX.DAT), variable::

    50 76 <payload size> [0A <block BE32>]...      sound -v  (GM_VoxStream)
    50 67 06 0A <block BE32>                       sound -g  (game-over voice)

  Blocks are byte_offset / 0x800.  0xFFFFFFFF is a sentinel; block 0 means the
  line lives on the other disc.

ZMOVIE (-> ZMOVIE.STR), 5 bytes::

    06 34 53 06 <movie id BE16>

  Movies are spawned by the GCL `chara` command as actor 0x3453, whose first
  argument is the movie's *name hash*, not an offset. The sector lives only in
  ZMOVIE.STR's own table, so STAGE.DIR needs no patching when movies move --
  see mgs_zmovie_table.py. The id is reported here so references can be
  validated against that table, and remapped if a movie is renamed.
"""

import struct
from dataclasses import dataclass

from mgs_stage_index import build_index, iter_regions, CODE_EXTENSIONS

SECTOR_SIZE = 0x800

ZMOVIE_NOTE = """\
ZMOVIE references name a movie, they do not point at one. STAGE.DIR holds the
movie's name hash; ZMOVIE.STR's own table maps that hash to a sector. Moving a
movie therefore changes ZMOVIE.STR and leaves STAGE.DIR alone -- use
mgs_zmovie_table.py for that. Patching a zmovie reference here rewrites the
*id*, which is only what you want when a movie has been renamed."""

# GCL bytecode: 0x06 introduces a 2-byte hashed string.
GCL_HASHED_STRING = 0x06
# Actor 0x3453 is the movie player; `chara` spawns it with the movie id.
MOVIE_ACTOR_HASH = 0x3453
ZMOVIE_TAG = bytes([GCL_HASHED_STRING]) + struct.pack(">H", MOVIE_ACTOR_HASH) \
             + bytes([GCL_HASHED_STRING])

# Known codec frequencies (big-endian uint16), used to reject false positives.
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
FREQ_SET = frozenset(FREQ_NAMES)

DEMO_TAG_A = bytes.fromhex("5073060a")
DEMO_TAG_B = bytes.fromhex("50700408")
VOX_TAG = bytes.fromhex("5076")        # sound -v
VOX_GAMEOVER_TAG = bytes.fromhex("5067")  # sound -g: 50 67 06 0A <block BE32>

NULL_REF = 0xFFFFFFFF


@dataclass
class Reference:
    """One reference found in STAGE.DIR."""
    kind: str           # "radio" | "demo" | "vox"
    pos: int            # absolute offset of the tag in STAGE.DIR
    value_pos: int      # absolute offset of the patchable value
    value_len: int      # width of the patchable value in bytes
    offset: int         # decoded byte offset into the target archive
    stage: str          # stage the reference lives in
    ext: str            # file type it was found in ("bin" / "gcx")
    extra: dict         # kind-specific detail (freq, span, block, ...)

    @property
    def is_null(self):
        return self.offset == NULL_REF


# ── scanners ────────────────────────────────────────────────────────────────

def scan_radio(buf, base, stage, ext, integral=False):
    """Yield RADIO references in ``buf`` (which starts at absolute ``base``)."""
    n = len(buf)
    i = 0
    while i < n - 7:
        if buf[i] != 0x01 or buf[i + 3] != 0x0A:
            i += 1
            continue
        freq = struct.unpack_from(">H", buf, i + 1)[0]
        if freq not in FREQ_SET:
            i += 1
            continue

        if integral:
            block = struct.unpack_from(">H", buf, i + 6)[0]
            yield Reference("radio", base + i, base + i + 6, 2,
                            block * SECTOR_SIZE, stage, ext,
                            {"freq": freq, "block": block, "integral": True})
        else:
            span = buf[i + 4]
            offset = struct.unpack(">I", b"\x00" + buf[i + 5:i + 8])[0]
            yield Reference("radio", base + i, base + i + 4, 4,
                            offset, stage, ext,
                            {"freq": freq, "span": span, "integral": False})
        i += 8


def scan_demo(buf, base, stage, ext):
    """Yield DEMO references in ``buf``."""
    n = len(buf)
    i = 0
    while i < n - 11:
        if buf[i:i + 4] == DEMO_TAG_A and buf[i + 8:i + 12] == DEMO_TAG_B:
            offset = struct.unpack_from(">I", buf, i + 4)[0]
            yield Reference("demo", base + i, base + i + 4, 4,
                            offset, stage, ext, {})
            i += 12
        else:
            i += 1


def scan_vox(buf, base, stage, ext):
    """Yield VOX references in ``buf``.

    A single Pv tag can carry several 0x0A-prefixed block values; each one is
    reported separately so it can be patched independently.  The game-over
    voice (``sound -g``, tag Pg) carries exactly one block and is matched only
    in its full ``50 67 06 0A`` form; its reference has ``option`` "g" in the
    metadata ("v" for the others).
    """
    n = len(buf)
    i = 0
    while i < n - 2:
        tag = buf[i:i + 2]
        if tag == VOX_GAMEOVER_TAG:
            if (i + 8 <= n and buf[i + 2] == 0x06 and buf[i + 3] == 0x0A):
                block = struct.unpack_from(">I", buf, i + 4)[0]
                yield Reference("vox", base + i, base + i + 4, 4,
                                block if block == NULL_REF else block * SECTOR_SIZE,
                                stage, ext, {"block": block, "option": "g"})
                i += 8
            else:
                i += 1
            continue
        if tag != VOX_TAG:
            i += 1
            continue

        payload_size = buf[i + 2]
        payload_end = i + 3 + payload_size
        if payload_end > n:
            i += 1
            continue

        pos = i + 3
        while pos < payload_end:
            if buf[pos] == 0x0A and pos + 5 <= payload_end:
                block = struct.unpack_from(">I", buf, pos + 1)[0]
                yield Reference("vox", base + i, base + pos + 1, 4,
                                block if block == NULL_REF else block * SECTOR_SIZE,
                                stage, ext, {"block": block, "option": "v"})
                pos += 5
            else:
                pos += 1
        i = payload_end


def scan_zmovie(buf, base, stage, ext):
    """Yield ZMOVIE references in ``buf``.

    The decoded "offset" is the movie's name hash; resolve it through
    ZMOVIE.STR's table to get a sector.
    """
    n = len(buf)
    i = 0
    while i < n - 4:
        i = buf.find(ZMOVIE_TAG, i)
        if i < 0 or i + 6 > n:
            return
        movie_id = struct.unpack_from(">H", buf, i + 4)[0]
        yield Reference("zmovie", base + i, base + i + 4, 2,
                        movie_id, stage, ext, {"movie_id": movie_id})
        i += 6


REF_KINDS = {
    "radio": scan_radio,
    "demo": scan_demo,
    "vox": scan_vox,
    "zmovie": scan_zmovie,
}


def find_references(data, kinds=("radio", "demo", "vox", "zmovie"), integral=False,
                    index=None, extensions=CODE_EXTENSIONS):
    """Scan STAGE.DIR for references of the requested kinds.

    ``extensions=None`` scans every indexed file; the default restricts the
    sweep to GCL-bearing regions, which is ~7x less data and removes the
    false positives that turn up in texture and audio blobs.
    """
    if index is None:
        index = build_index(data)

    refs = []
    for region in iter_regions(index, extensions):
        buf = data[region.start:region.end]
        for kind in kinds:
            scanner = REF_KINDS[kind]
            if kind == "radio":
                refs.extend(scanner(buf, region.start, region.stage_name,
                                    region.ext, integral=integral))
            else:
                refs.extend(scanner(buf, region.start, region.stage_name,
                                    region.ext))
    refs.sort(key=lambda r: (r.pos, r.value_pos))
    return refs


# ── patching ────────────────────────────────────────────────────────────────

def patch_reference(data: bytearray, ref: Reference, new_offset: int,
                    call_size: int = 0):
    """Rewrite one reference in place to point at ``new_offset``.

    ``call_size`` is only used for non-Integral RADIO references, whose span
    byte has to be recomputed from the call's length.  Returns True if any
    byte actually changed.
    """
    before = bytes(data[ref.value_pos:ref.value_pos + ref.value_len])

    if ref.kind == "radio":
        if ref.extra["integral"]:
            if new_offset % SECTOR_SIZE:
                raise ValueError(
                    f"Integral radio offset 0x{new_offset:X} is not 0x800-aligned")
            block = new_offset // SECTOR_SIZE
            if block > 0xFFFF:
                raise ValueError(f"Integral radio block {block} exceeds 16 bits")
            data[ref.value_pos:ref.value_pos + 2] = struct.pack(">H", block)
        else:
            if new_offset > 0xFFFFFF:
                raise ValueError(
                    f"Radio offset 0x{new_offset:X} exceeds the 3-byte field")
            if call_size > 0:
                within = new_offset % SECTOR_SIZE
                sectors = -(-(within + call_size) // SECTOR_SIZE)  # ceil
                span = max(sectors - 1, 0)
                if span > 0xFF:
                    raise ValueError(
                        f"Radio span {span} exceeds one byte "
                        f"(offset 0x{new_offset:X}, call size {call_size})")
                data[ref.value_pos] = span
            # call_size == 0 means the caller supplied no sizes; leave the span
            # byte alone rather than recomputing it from a length we don't know.
            data[ref.value_pos + 1:ref.value_pos + 4] = \
                struct.pack(">I", new_offset)[1:4]

    elif ref.kind == "demo":
        data[ref.value_pos:ref.value_pos + 4] = struct.pack(">I", new_offset)

    elif ref.kind == "vox":
        if new_offset % SECTOR_SIZE:
            raise ValueError(
                f"VOX offset 0x{new_offset:X} is not 0x800-aligned")
        data[ref.value_pos:ref.value_pos + 4] = \
            struct.pack(">I", new_offset // SECTOR_SIZE)

    elif ref.kind == "zmovie":
        # The value is a movie name hash, not an offset.
        if not 0 <= new_offset <= 0xFFFF:
            raise ValueError(f"Movie id 0x{new_offset:X} does not fit in 16 bits")
        data[ref.value_pos:ref.value_pos + 2] = struct.pack(">H", new_offset)

    else:
        raise ValueError(f"Unknown reference kind: {ref.kind}")

    return bytes(data[ref.value_pos:ref.value_pos + ref.value_len]) != before
