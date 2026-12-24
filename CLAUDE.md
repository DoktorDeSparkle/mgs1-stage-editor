# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Python 3 toolkit for extracting, modifying, and recompiling Metal Gear Solid (PS1) STAGE.DIR archives. STAGE.DIR is a multi-level archive format used in MGS1 that contains stages, each with their own files (textures, models, scripts, sounds, etc.).

The project has no external dependencies—it uses only Python standard library modules.

## Common Commands

```bash
# Build names/joydict.txt from JoyDict (once; not committed, JoyDict has no license)
python3 mgs_fetch_names.py

# Extract a STAGE.DIR file (dictionary names; --dar also unpacks every .dar)
python3 mgs_stage_extract.py STAGE.DIR [output_directory] [--dar] [--no-names] \
    [--stage s03a,d01a]

# Recompile from stages.txt + data.cnf (default; .dar.d folders packed back in)
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR]

# Same, but with a folder of changed files laid over the extraction (repeatable)
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR] --overlay <overlay_directory>

# Recompile from _manifest.json raw TOC entries, or from raw stage blobs
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR] --manifest
python3 mgs_stage_recompile.py <extracted_directory> [output_STAGE.DIR] --raw

# Unpack / pack one .dar archive
python3 mgs_dar.py unpack 0000.dar [0000.dar.d]
python3 mgs_dar.py pack   0000.dar.d [0000.dar]

# Run round-trip test (.dar round-trip, extract, recompile all three ways)
python3 mgs_stage_test.py STAGE.DIR

# Edit and guard tests for list mode (odd-size edits, add/rename, .dar edits,
# stage reorder, and every refusal)
python3 mgs_stage_list_test.py STAGE.DIR

# Compare two STAGE.DIR files with detailed diff analysis
python3 mgs_stage_diff.py <original> <recompiled> [extracted_directory]

# Index the files inside a STAGE.DIR (per-extension totals, region listing)
python3 mgs_stage_index.py STAGE.DIR [--summary] [--ext gcx,bin] [--stage s10a]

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
   └─ Each Stage (DATACNF, src/libfs/datacnf.h in the decomp):
      ├─ Stage TOC (8-byte entries, different from master)
      │  ├─ Header: [toc_sectors: uint8][pad: uint8][stage sectors: uint16]
      │  ├─ File entries: [id: uint16][region: uint8][ext letter: uint8][size/offset: uint32]
      │  └─ Terminator: 8 zero bytes
      └─ File Data
         ├─ Files listed BEFORE the c-terminator (each 0x800-aligned)
         ├─ C-family packed region (0x800-aligned start, members 4-byte aligned)
         └─ Files listed AFTER the c-terminator (each 0x800-aligned)
```

The header's first byte is the number of sectors the TOC occupies — the loader
decrements it once per sector read (`StageConfigReadyCallback`). It is 1 on
every retail stage, but a stage with more than ~253 files needs 2.

Stage TOC entry order is always `s? r? n* c+ T s*` on all six retail discs —
the overlay `.bin`, `.dar` archives, the packed `.cache` files, the c-family
terminator, then sound data. The entries after the terminator are ordinary
sector-aligned files whose data resumes at the next sector boundary past the
packed region; **the TOC does not end at the c-family terminator**, it ends at
the 8-byte zero terminator.

### Critical Alignment Rules

- **Sector size**: 0x800 (2048) bytes - PSX CD-ROM sector size
- **TOC placement**: Always starts at offset 0, ends on sector boundary
- **File data**: Starts at first sector boundary after TOC
- **Normal files**: Each file starts on 0x800-byte boundary
- **C-family files**: Start together on a sector boundary after the normal files that precede the c-terminator; individual members are 4-byte aligned
- **Stage blocks**: Each stage occupies an integer number of sectors

### File Type System

A TOC entry's three identifying bytes are (`DATACNF_TAG` in the decomp):
- **id** — `GV_StrCode(basename)`, a 16-bit hash (`mgs_names.strcode`)
- **region** — where the file is loaded (`src/libfs/stageld.c`):
  `s` .sound, `r` .resident, `n` .nocache, `c` .cache
- **ext letter** — the extension's first letter; the game dispatches loaders on it

The manifests still call region and letter `family` and `type`. They are not a
two-character extension: `s,b` is a `.bin` in the sound region (the stage
overlay), not an `.sb` file.

| region | letters seen on retail discs |
|---|---|
| `s` .sound | `b` .bin (overlay), `w` .wvx, `e` .efx, `m` .mdx |
| `r` .resident, `n` .nocache | `d` .dar (always walked as a DAR archive) |
| `c` .cache | `k` .kmd, `l` .lit, `h` .hzm, `g` .gcx, `o` .oar, `p` .pcx, `i` .img, `r` .rar, `s` .sgt, `z` .zmd, `c` .con |

`mgs_names.EXT_BY_LETTER` is the letter → extension table; unknown letters
extract as `.xNN`. Only `.dar` entries ever repeat an (id, letter) pair in one
stage (they all have id 0); a repeat in `.cache` would collide in the game's
file cache, so the recompiler refuses one.

**C-family packed files** (`region=0x63='c'`):
- Their "size" field in TOC is actually a **relative offset** within the c-family data region
- All c-family files are packed together with 4-byte alignment (not sector alignment)
- Terminated by special entry with `letter=0xFF` containing total size of c-family data

`.oar` in `.cache` is packed like every other c-family type. Its TOC value is a
*relative offset*, and the offsets interleave monotonically with the
surrounding `.kmd` entries. Treating it as a size inflates every later offset
past the end of the stage.

### Names

Original filenames are not stored. `names/joydict.txt` maps `id.letter` to a
name. It is built by `mgs_fetch_names.py` from a pinned commit of
[JoyDict](https://github.com/Joy-Division/JoyDict) (`mgs1/stage.dir/common.txt`
and `mgs1/stage.dar/common.txt`), computing each id with `GV_StrCode` rather
than trusting a table. JoyDict has no license, so the file is gitignored and
never committed. Without it, extraction names everything by hex id.
Every entry is checked against `GV_StrCode` on load and mismatches are dropped.

Names are unique **ignoring case**. JoyDict has pairs like `m07_wc_wash4.pcx` /
`M07_wc_wash4.pcx` in one `.dar`; on a case-insensitive filesystem (macOS,
Windows) writing both leaves one file with the other's bytes, which rebuilt a
wrong `.dar` without any error until this was fixed. The second name gets a
`_1` suffix and an explicit id, and the list readers refuse two lines that
differ only in case.
Where several names share a hash, one mentioning the stage wins and the rest
are noted in data.cnf as `# also: …`. Anything without a name falls back to its
hex id. Six real names look like hex ids (`d03a.bin`…), which is why data.cnf
spells out the id for any hex-looking stem.

### DAR archives

A `.dar` (the payload of an `r`/`n` entry) has no header: members sit back to
back, each `[id: uint16][ext letter: uint16][size: uint32][data]`, with no
alignment (`DARFILE_TAG`, walked by `LoadDataArchives`). Every one of the
~19,000 members on each retail disc parses cleanly with the high ext byte 0.
`mgs_dar.py` is ported from `mgs1-scripts/StageDirTools/extractDar.py` and
`assmembleDar.py`, and still packs folders those scripts wrote.

### File Lists

The default rebuild source. Edit these to add, remove, rename or reorder:

**`stages.txt`** — stage directories in archive order. `--stage` extraction still
writes every stage here (and leaves an existing `stages.txt` alone), so a
partial extraction refuses to recompile instead of producing a partial archive. The TOC name is the
directory name without its `stage_NNN_` prefix, so a new stage can simply be
a directory called `mystage`.

**`stage_NNN_name/data.cnf`** — the stage's files in TOC order under
`.sound` / `.resident` / `.nocache` / `.cache` section headings. The id is
`GV_StrCode(stem)` unless the line gives `id=XXXX`. The c-family terminator is
implied by the end of the `.cache` section.

```
.sound
d03a.bin             id=c6f3
.nocache
0000.dar             id=0000
.cache
03a.kmd
scenerio.gcx
.sound
wv000011.wvx
```

**`NAME.dar.d/_dar.txt`** — members of an unpacked `.dar`, same syntax, plus a
`# source-sha1` line. On rebuild the folder wins if only it changed, the `.dar`
wins if only it changed, and the build refuses if both did.

The list recompiler refuses, rather than guesses, on: a bare hex-looking name
without `id=`, files on disk that aren't listed, listed files that are missing,
empty files, a `.dar` outside `.resident`/`.nocache`, a non-sound type in
`.sound`, duplicate `.cache` ids, section order other than `[srn]* c+ s*`, a
stage name over 8 characters or repeated, and TOC/stage/master sizes past their
field limits. Nothing is written when it refuses. `*.bak` files (left by
`mgs1-scripts` `patchOverlays.py --in-place`) are ignored.

The overlay patcher in `mgs1-scripts/StageDirTools` finds each stage's overlay
through `_manifest.json` (region `s`, letter `b`), so it works on both `.sb`
and `.bin` extractions and never picks up `_raw_stage.bin`.

### Manifest System

Extraction also writes JSON manifests (used by `--manifest` and by
`mgs_stage_diff.py`):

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
1. Extract: `mgs_stage_extract.py STAGE.DIR extracted/ --dar`
2. Edit files, `data.cnf`, `.dar.d/` folders or `stages.txt`
3. Recompile: `mgs_stage_recompile.py extracted/ STAGE_new.DIR`
4. If the output looks wrong: `mgs_stage_diff.py STAGE.DIR STAGE_new.DIR extracted/`

**Raw mode workflow** (when not modifying individual files):
1. Extract once to get structure
2. Recompile with `--raw` flag—uses `_raw_stage.bin` blobs directly
3. Preserves exact stage internals

### Size Field Handling

When recompiling from file lists or manifests (non-raw mode):
- **Master header**: byte size of the stage entries (stage count × 12)
- **Master TOC**: each stage's block follows from the previous stage's sectors
- **Stage header**: TOC sector count and total stage sectors
- **Stage TOC normal files**: size = actual file data length
- **Stage TOC c-family**: offsets from the actual 4-byte-aligned layout, terminator gets total size

This ensures the recompiled archive accurately reflects any file modifications.

## Key Implementation Details

### Deduplication in Extraction

Multiple files in a stage can resolve to the same filename (every `.dar` has
id 0). The extractor adds a counter suffix — `0000.dar`, `0000_1.dar` — and
writes the id explicitly in data.cnf, since the suffixed name no longer hashes
to it.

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
reference lives in a `.gcx` (script) file or the `.bin` stage overlay. `mgs_stage_index.py`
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
- `hashlib`, `re`, `argparse`
- `tempfile`, `shutil` (for testing)
