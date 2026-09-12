# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Python 3 toolkit for extracting, modifying, and recompiling Metal Gear Solid (PS1) STAGE.DIR archives. STAGE.DIR is a multi-level archive format used in MGS1 that contains stages, each with their own files (textures, models, scripts, sounds, etc.).

The project has no external dependencies—it uses only Python standard library modules.

## Common Commands

```bash
# Extract a STAGE.DIR file
python3 mgs_stage_extract.py STAGE.DIR [output_directory]

# Recompile from extracted files (recalculates sizes in TOC)
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR]

# Recompile using raw stage blobs (faster, preserves exact stage internals)
# This produces byte-for-byte identical output
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR] --raw

# Run round-trip test (extract → recompile → verify hash match)
python3 mgs_stage_test.py STAGE.DIR

# Compare two STAGE.DIR files with detailed diff analysis
python3 mgs_stage_diff.py <original> <recompiled> [extracted_directory]

# Index the files inside a STAGE.DIR (per-extension totals, region listing)
python3 mgs_stage_index.py STAGE.DIR [--summary] [--ext gcx,sb] [--stage s10a]

# Report the references STAGE.DIR holds into RADIO.DAT / DEMO.DAT / VOX.DAT
python3 mgs_stage_offsets.py STAGE.DIR --report [--integral]

# Rewrite those references after the target archives have been rebuilt
python3 mgs_stage_offsets.py STAGE.DIR -o STAGE-new.DIR \
    --demo  old-demo.json  new-demo.json \
    --vox   old-vox.json   new-vox.json \
    --radio old-radio.json new-radio.json [--radio-sizes sizes.json]

# Round-trip test the reference scanner and patcher
python3 mgs_stage_offsets_test.py STAGE.DIR [--integral]

# Read or rewrite the movie table at the head of ZMOVIE.STR
python3 mgs_zmovie_table.py ZMOVIE.STR [--stage STAGE.DIR]
python3 mgs_zmovie_table.py ZMOVIE.STR -o NEW.STR --set 6137=5200

# Scan every version for radio call / demo references
research-scripts/scan_radio_calls.sh      # BUILD_SRC=... to override the source tree
research-scripts/scan_demos.sh
```

## Architecture

### STAGE.DIR Format Structure

```
STAGE.DIR (master archive)
├─ Master TOC (Table of Contents)
│  ├─ Header: 4 bytes (0x00000480)
│  ├─ Stage entries: 12 bytes each
│  │  [stage_name: 8 bytes ASCII, null-padded][block: uint32 LE]
│  │  where block number * 0x800 = file offset
│  └─ Padded to 0x800 boundary
│
└─ Stage Data Blocks (sector-aligned, starting at 0x800)
   └─ Each Stage:
      ├─ Stage TOC (8-byte entries, different from master)
      │  ├─ Header: [word0: uint16][sectors: uint16]
      │  ├─ File entries: [file_id: uint16][family: uint8][type: uint8][size/offset: uint32]
      │  └─ Terminator: 8 zero bytes
      └─ File Data
         ├─ Normal files listed BEFORE the c-terminator (each 0x800-aligned)
         ├─ C-family packed region (0x800-aligned start, members 4-byte aligned)
         └─ Normal files listed AFTER the c-terminator (each 0x800-aligned)
```

Stage TOC entry order is always `n+ c+ T n*` — a run of normal entries, a run
of packed c-family entries, the c-family terminator, then any remaining normal
entries. Normal entries are never interleaved among the packed ones. The
entries after the terminator are ordinary sector-aligned files whose data
resumes at the next sector boundary past the packed region; **the TOC does not
end at the c-family terminator**, it ends at the 8-byte zero terminator.

### Critical Alignment Rules

- **Sector size**: 0x800 (2048) bytes - PSX CD-ROM sector size
- **TOC placement**: Always starts at offset 0, ends on sector boundary
- **File data**: Starts at first sector boundary after TOC
- **Normal files**: Each file starts on 0x800-byte boundary
- **C-family files**: Start together on a sector boundary after the normal files that precede the c-terminator; individual members are 4-byte aligned
- **Stage blocks**: Each stage occupies an integer number of sectors

### File Type System

Files are identified by `(family_byte, type_byte)` pairs:
- Family byte: First character of file type (e.g., 's'=stage, 'd'=dar, 'p'=pcx, 'c'=packed)
- Type byte: Second character or sub-type identifier
- Extensions are mapped through `EXTENSION_MAP` in mgs_stage_extract.py

**C-family packed files** (`family=0x63='c'`):
- Their "size" field in TOC is actually a **relative offset** within the c-family data region
- All c-family files are packed together with 4-byte alignment (not sector alignment)
- Terminated by special entry with `type=0xFF` containing total size of c-family data
- C-family extensions based on type byte:
  - `c,k` (0x63,0x6B) → .kmd (model files)
  - `c,l` (0x63,0x6C) → .lit (lights data)
  - `c,h` (0x63,0x68) → .hzm (hazard/collision)
  - `c,g` (0x63,0x67) → .gcx (bytecode functions)
  - `c,p` (0x63,0x70) → .pcc (packed PCX bitmaps)
  - `c,i` (0x63,0x69) → .img (generic image)
  - `c,r` (0x63,0x72) → .rar (archives)
  - `c,s` (0x63,0x73) → .sgt (stage sound/generic)
  - `c,z` (0x63,0x7A) → .zmd (animation data)
  - `c,c` (0x63,0x63) → .con (generic/variable)

`c,o` (0x63,0x6F) → .oar is packed like every other c-family type. Its TOC
value is a *relative offset*, and the offsets of the `c,o` entries interleave
monotonically with the surrounding `c,k` entries, which is how you can tell.
Treating it as a size inflates every later offset past the end of the stage.

### Manifest System

Both extract and recompile operations use JSON manifests:

**Master manifest** (`_master_manifest.json`):
- Contains master header values and raw TOC entries (as hex strings)
- Lists all stages with offsets, sizes, and metadata
- Preserves original TOC structure for perfect reconstruction

**Per-stage manifests** (`stage_XXX_YYYY/_manifest.json`):
- Stage header values and raw TOC entries
- List of all files with offsets, sizes, family/type bytes
- Marks which files are c-family for special handling
- Used by recompile to rebuild stage with updated sizes

**Raw stage blobs** (`_raw_stage.bin`):
- Complete binary of each stage preserved during extraction
- Enables fast recompilation with `--raw` mode
- Useful when you only need to modify stage order/selection, not individual files

### Workflow Patterns

**Typical modification workflow:**
1. Extract: `mgs_stage_extract.py STAGE.DIR extracted/`
2. Modify individual files in `extracted/stage_XXX_YYYY/`
3. Recompile: `mgs_stage_recompile.py extracted/ STAGE_new.DIR`
4. Test: `mgs_stage_test.py STAGE_new.DIR`
5. If tests fail: `mgs_stage_diff.py STAGE.DIR STAGE_new.DIR extracted/`

**Raw mode workflow** (when not modifying individual files):
1. Extract once to get structure
2. Modify stage selection/order in master manifest
3. Recompile with `--raw` flag—uses `_raw_stage.bin` blobs directly
4. Much faster, preserves exact stage internals

### Size Field Handling

When recompiling from manifests (non-raw mode):
- **Master TOC**: Update each stage's size to match rebuilt stage blob length
- **Stage TOC normal files**: Update size to actual file data length
- **Stage TOC c-family**: Update offsets based on actual layout, terminator gets total size
- **Master header word1**: Update to total size in sectors

This ensures the recompiled archive accurately reflects any file modifications.

## Key Implementation Details

### Deduplication in Extraction

Multiple files can have the same extension and file_id. The extractor uses a counter suffix:
- First occurrence: `{file_id:04x}.{ext}`
- Subsequent: `{file_id:04x}_{counter}.{ext}`

### TOC Raw Preservation

Both extractors save raw TOC entries as hex strings in manifests. This allows perfect reconstruction of:
- Original file_id hashes (kojima hash of original filename)
- Family/type bytes exactly as in original
- Any unknown/special flag values

### Perfect Round-Trip Goal

The test suite (`mgs_stage_test.py`) verifies that extract → recompile produces an **exact byte-for-byte match** with the original. This is critical for:
- Ensuring the archive format is fully understood
- Avoiding corruption when modifying game data
- Validating that alignment and size calculations are correct

If round-trip fails, use `mgs_stage_diff.py` to identify:
- Which stages differ
- Which files within stages differ
- Exact byte offsets and hex values
- Whether differences are in TOC, padding, or actual file data

## Cross-Archive References

STAGE.DIR points at the other game archives from inside GCL bytecode, so every
reference lives in a `.sb` (stage binary) or `.gcx` (script) file. `mgs_stage_index.py`
locates those regions — about 14% of the archive — and the scanners sweep only
them. That is ~5-7x faster than a whole-file scan and it also removes false
positives: a full sweep of usa-d1 turns up 47 extra VOX "references" in .dar /
.oar / .kmd data, 46 of which decode to block numbers larger than VOX.DAT could
ever hold. Pass `--full` to any scanner to sweep everything anyway.

| Target | Pattern | Patchable field |
|---|---|---|
| RADIO.DAT | `01 <freq BE16> 0A <span> <offset BE24>` | span byte + 3-byte offset |
| RADIO.DAT (Integral) | `01 <freq BE16> 0A <2 bytes> <block BE16>` | 2-byte block |
| DEMO.DAT | `50 73 06 0A <offset BE32> 50 70 04 08` | 4-byte offset |
| VOX.DAT | `50 76 <payload size> [0A <block BE32>]...` | each 4-byte block |
| ZMOVIE.STR | `06 34 53 06 <movie id BE16>` | 2-byte id (a name, not a position) |

- `span` is `ceil((offset % 0x800 + call_size) / 0x800) - 1` — how many extra
  sectors past the first the game must read to pull in the whole call. It can
  only be recomputed when call sizes are supplied (`--radio-sizes`); without
  them `mgs_stage_offsets.py` leaves it alone, which is safe only if the call's
  position within its sector did not change.
- `0xFFFFFFFF` is a null reference everywhere and is never patched.
- A VOX block of 0 means the line lives on the other disc.
- Blocks are byte offsets divided by 0x800; DEMO and non-Integral RADIO store
  raw byte offsets.

**The Integral RADIO format is not auto-detectable.** Integral's RADIO.DAT is
12.6 MB, which fits inside the standard 3-byte offset field, so an Integral disc
read *without* `--integral` decodes to offsets that look perfectly plausible and
would silently patch the wrong bytes. The byte-4 distributions overlap too much
to tell the formats apart structurally. `mgs_stage_offsets.py` resolves it with
the offset map instead: it decodes both ways, compares how many references each
reading finds in the supplied map, and aborts if the other reading wins.

### GCL encoding

These patterns are not opaque magic numbers — they fall out of the GCL bytecode
format, which the `mgs_reversing` decompilation documents in `src/libgcl/`:

| byte | meaning |
|---|---|
| `0x01` | SHORT — 2-byte value |
| `0x06` | HASHED_STRING — 2-byte name hash |
| `0x08` | PROC_CALL — 2-byte proc name hash |
| `0x0A` | TABLE_CODE — 4-byte pointer into VOX.DAT / DEMO.DAT / RADIO.DAT |
| `0x50` | PARAMETER — `50 <option letter> <size> <payload…>`, payload is size-1 bytes |
| `0x60` | COMMAND — `60 <len BE16> <cmd hash BE16> <cmdline off8> <params…>` |

So the demo pattern is not a "tag": `50 73 06 0A …` is the `-s` option carrying a
TABLE_CODE, and the `50 70 04 08 …` that follows is the `-p` option carrying the
callback proc. Command hashes are in `src/libgcl/hash.h` (`demo` = 0xA242,
`str_status` = 0xE43C, `chara` = 0x9906). `.gcx` files are named by the hash of
the script they hold — `ea54.gcx` is `scenerio`, `a242.gcx` is `demo`.

### ZMOVIE.STR

**STAGE.DIR names movies; it never points at them.** Movies are spawned by the
`chara` command as actor `0x3453`, whose first argument is the movie's name
hash:

```
60 00 1e           command, length 0x1e
99 06 07           hash 0x9906 = chara
06 34 53           actor 0x3453 (the movie player)
06 97 ED           movie name hash          <-- the reference
50 69 04 01 00 1E  -i 30
50 6F 04 01 00 1E  -o 30
50 70 04 08 AD 2D  -p <callback proc>
00 00              end
```

The actor calls `FS_GetMovieInfo(id)`, which searches the table at the head of
ZMOVIE.STR and returns that movie's sector. So **moving a movie changes
ZMOVIE.STR only** — `mgs_zmovie_table.py` is the adjuster; `mgs_stage_offsets.py`
reports zmovie references but never patches them.

ZMOVIE.STR's first 0x920 block:

```
+0x00  8 bytes   XA subheader
+0x08  uint32    movie count (4 on every retail disc, max 8)
+0x0C  entries, 8 bytes each:
         uint16  movie name hash
         uint16  frame count
         uint32  start sector, relative to ZMOVIE.STR
```

Sectors are 0x920 (2336) bytes; the game adds ZMOVIE.STR's own LBA before
handing the value to the CD BIOS. Movies are packed back to back from sector 1
with no gaps — `mgs_zmovie_table.py --relayout` reproduces the stock table
exactly on all six discs.

There are 8 movies across the two discs, 4 per disc, and STAGE.DIR is identical
on both — so on any one disc half the referenced ids are "not in table", which
is correct, not a bug:

| id | disc | stages |
|---|---|---|
| 0x97ED, 0x6137, 0x2302 | 1 | s08b (+s08br) |
| 0x38D0 | 1 | s04b, s04c (+s04br) |
| 0xE80C, 0x9CD7 | 2 | d18a |
| 0xEE52, 0x22B4 | 2 | ending, roll |

## Python Version

This project requires **Python 3.x** (uses f-strings, pathlib, type hints in some places).

No external dependencies required—only stdlib imports:
- `sys`, `os`, `struct`, `json`, `pathlib`
- `hashlib`, `tempfile`, `shutil` (for testing)
