# MGS1 Stage Editor

> **Work in progress.** The archive format tooling round-trips byte-exact on
> every retail disc, but this is an active research project. Interfaces, file
> layouts and manifest formats may change without notice, and some tools are
> still missing pieces — see [TODO.md](TODO.md). Back up your files.

Tools for extracting, modifying and rebuilding `STAGE.DIR`, the stage archive
from *Metal Gear Solid* for the PlayStation, and for keeping its references into
the game's other archives correct after those archives are rebuilt.

It was built to support subtitle and undub work, where rebuilding `RADIO.DAT`,
`DEMO.DAT`, `VOX.DAT` or `ZMOVIE.STR` moves their contents and leaves the
pointers inside `STAGE.DIR` stale.

## No game data is included

This repository contains **only original tooling and format documentation**.
It ships no game files, no extracted assets, no script text and no dialogue.
You need your own legally obtained copy of the game to use it.

Anything derived from game data — extracted stages, scan results, radio call
mappings — is generated locally and excluded by `.gitignore`. Please keep it
that way if you contribute.

## Requirements

- Python 3.9+
- No third-party packages; standard library only

## Supported discs

Verified on all six retail discs:

| Version | Disc 1 | Disc 2 |
|---|---|---|
| Japanese | ✓ | ✓ |
| USA | ✓ | ✓ |
| Integral | ✓ | ✓ |

Also tested: the US *VR Missions* disc (`SLUS_009.57`, its own `STAGE.DIR`). The
Integral VR Missions disc has not been tested.

"Verified" means extract → recompile reproduces the original `STAGE.DIR`
byte-for-byte, and the reference patcher passes its identity, shift and
blast-radius tests. Integral discs need `--integral` for RADIO references; the
patcher detects the mismatch and refuses to write if you forget.

## Tools

### Archive

| Script | Purpose |
|---|---|
| `mgs_stage_extract.py` | Extract every stage and file with original names where known; `--dar` also unpacks every `.dar` |
| `mgs_stage_recompile.py` | Rebuild `STAGE.DIR` from the editable file lists (or `--manifest`, or raw stage blobs with `--raw`) |
| `mgs_dar.py` | Unpack or pack a single `.dar` texture/model archive |
| `mgs_fetch_names.py` | Download JoyDict's filename lists and build the local name dictionary |
| `mgs_stage_test.py` | Round-trip test: extract, recompile all three ways, compare hashes |
| `mgs_stage_list_test.py` | Edit and guard tests: odd-size edits, added and renamed files, `.dar` edits, stage reordering, every refusal |
| `mgs_stage_overlay.py`, `mgs_stage_overlay_test.py` | `--overlay` folders: replace files at rebuild time without touching the extraction |
| `mgs_stage_diff.py` | Locate differences between two `STAGE.DIR` files |
| `mgs_stage_index.py` | Map every file in the archive in memory, without extracting |

```bash
python3 mgs_fetch_names.py            # once: build names/joydict.txt
python3 mgs_stage_extract.py STAGE.DIR extracted/ --dar
# ... edit files, extracted/stages.txt, stage_NNN_name/data.cnf,
#     or the members inside stage_NNN_name/*.dar.d/ ...
python3 mgs_stage_recompile.py extracted/ STAGE_new.DIR
python3 mgs_stage_test.py STAGE.DIR
```

Each stage's `data.cnf` lists its files in load order under `.sound`,
`.resident`, `.nocache` and `.cache` headings. A file's id is the game's hash of
its name unless the line gives `id=XXXX`, so adding a file is a matter of
dropping it in the directory and listing it. `stages.txt` sets stage order. The
recompiler refuses anything it can't build faithfully — unlisted or missing
files, hex-looking names without an id, a `.dar` edited both directly and
through its folder, and so on — and writes nothing when it does.

File names come from [JoyDict](https://github.com/Joy-Division/JoyDict)'s list of
original MGS1 filenames. JoyDict has no license, so it is not included here:
`mgs_fetch_names.py` downloads it from a pinned commit into `names/joydict.txt`
(gitignored). Without it, or with `--no-names`, files are named by hex id.
`--stage s03a,d01a` extracts only the named stages.

### Replacing files: edit in place, or use an overlay

Recompile reads the extracted folder, so you can overwrite a file there. That
loses the original, so you can also keep your changes in a separate overlay
folder that mirrors the extraction's layout and holds only what you changed:

```bash
python3 mgs_stage_recompile.py extracted/ STAGE_new.DIR --overlay mods/
```

`mods/stage_041_s11g/0000.dar.d/1732.pcx` replaces that member and
`mods/stage_041_s11g/foo.gcx` replaces that file. `--overlay` can be repeated
and the later folder wins. Overlay files must already exist in the extraction
(add new files to the extraction and list them in `data.cnf`), may not be empty,
and can't be layout files (`stages.txt`, `data.cnf`, `_dar.txt`). The extraction
is never modified. Check an overlay build with
`python3 mgs_stage_overlay_test.py STAGE.DIR`.

### Cross-archive references

`STAGE.DIR` points into the other archives from inside its GCL script bytecode.

| Script | Purpose |
|---|---|
| `mgs_stage_refs.py` | Reference formats and scanner (library) |
| `mgs_stage_offsets.py` | Report references, or rewrite them after a rebuild |
| `mgs_stage_offsets_test.py` | Identity / shift / blast-radius tests for the patcher |
| `mgs_zmovie_table.py` | Read or rewrite the movie table at the head of `ZMOVIE.STR` |

```bash
# What does this STAGE.DIR point at?
python3 mgs_stage_offsets.py STAGE.DIR --report

# Repoint references after rebuilding the target archives
python3 mgs_stage_offsets.py STAGE.DIR -o STAGE_new.DIR \
    --demo  old-demo.json  new-demo.json \
    --vox   old-vox.json   new-vox.json \
    --radio old-radio.json new-radio.json

# Movies are positioned by ZMOVIE.STR's own table, not by STAGE.DIR
python3 mgs_zmovie_table.py ZMOVIE.STR --stage STAGE.DIR
```

Offset maps are JSON objects of `{"entry_id": "hex byte offset"}`. Old and new
maps are joined on the entry id.

Scans cover only the `.gcx` scripts and `.bin` overlays that can hold script bytecode —
about 14% of the archive. That is several times faster than sweeping the whole
file and avoids false matches in texture and audio data. Pass `--full` to the
research scanners to sweep everything anyway.

### Research

| Path | Purpose |
|---|---|
| `research-scripts/` | Per-stage catalogues of radio call and demo references |
| `radio_call_matcher.py`, `radio_matcher/` | Match Japanese radio call offsets to their USA counterparts |

These read game data from a local source tree, so their output is not
committed. `research-scripts/scan_*.sh` look for it beside this repo and accept
`BUILD_SRC=/path/to/build-src` to point elsewhere.

## Format documentation

[CLAUDE.md](CLAUDE.md) is the working reference for everything learned so far:
the `STAGE.DIR` layout, the c-family packed region, GCL bytecode encoding, every
reference pattern and the `ZMOVIE.STR` movie table. It started as notes for an
AI coding assistant and doubles as the most complete description of the format
in the repo.

## Status

Working:

- Byte-exact extract and rebuild of `STAGE.DIR`, including `.dar` archives
- Editable file lists: add, remove, rename and reorder files and stages
- Reference scanning for RADIO, DEMO, VOX and ZMOVIE
- Reference patching for RADIO, DEMO and VOX
- `ZMOVIE.STR` movie table rewriting

Known gaps (details in [TODO.md](TODO.md)):

- VOX patching covers `sound -v` but not `sound -g`, the game-over voice line
- RADIO patching preserves each reference's sector-span byte unless call sizes
  are supplied with `--radio-sizes`

## Acknowledgements

Original filenames come from [JoyDict](https://github.com/Joy-Division/JoyDict)
by Joy-Division, fetched at use time and not redistributed.

Format details for GCL bytecode, the CD file table and the movie table were
confirmed against [FoxdieTeam/mgs_reversing](https://github.com/FoxdieTeam/mgs_reversing),
the *Metal Gear Solid Integral* decompilation project. No code from it is
included here.

## Legal

This is an unofficial fan project, not affiliated with or endorsed by Konami.
*Metal Gear Solid* is a trademark of Konami Digital Entertainment. All game
content remains the property of its respective owners.
