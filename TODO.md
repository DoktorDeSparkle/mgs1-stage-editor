# Action Items

## 1. VOX adjusters miss `sound -g` (game-over vox)

**Status:** confirmed, not yet fixed. Affects the tools in `mgs1-undub`, not this repo.

`myScripts/StageDirTools/voxOffsetAdjuster.py` and the GUI's VOX pass
(`mgs-qt-ui/mgs-undubbed-gui/src/mainwindow.py`, around the `adjustVoxOffsets`
call) scan for the two-byte sequence `50 76`. That is the GCL option `-v`, so
they catch `sound -v` and nothing else.

`sound` takes **two** options carrying a VOX.DAT block, and the scan only sees one:

| option | bytes | handler (`src/Game/alert.c`) | refs in usa-d1 |
|---|---|---|---|
| `-v` | `50 76 06 0A <block BE32>` | `GM_VoxStream(voxCode, proc)` | 112 |
| `-g` | `50 67 06 0A <block BE32>` | `GM_GameOverVox_800AB45C = value` | **2300** |

Evidence that the `-g` hits are real and not pattern noise:

- all 2300 land inside `.gcx` files — none in the `.bin` overlays, none in texture or audio data
- only 27 distinct values
- every value is a valid VOX.DAT block (VOX.DAT tops out at block 98,885)
- the decomp names the destination `GM_GameOverVox`

**Impact:** if VOX.DAT entries move, the game-over voice line
keeps pointing at the old block. The existing adjuster will not report this,
because it guards with `if oldBlock in blockMap` and simply never sees the ref.

**Fix:** scan for the option, not the letter — reuse `scan_vox` in
`mgs_stage_refs.py` and extend it to `-g`. The patch field and encoding are
identical (4-byte big-endian block), so this is a scan-pattern change only.

**Also unverified:** `50 6f 06 0A` (`-o`) — 50 hits in usa-d1, all in `.gcx`,
all one value (0x175BA), which is a plausible VOX block. `radio -o` exists but
takes a hash first, so this is some other command's `-o`. Identify the enclosing
command before deciding whether it needs patching.

## 2. ZMOVIE table of contents — closed

The hypothesis that ZMOVIE's own table of contents is why nothing in STAGE.DIR
needed patching is **correct**, and it is now documented in CLAUDE.md.
STAGE.DIR names movies by hash; ZMOVIE.STR's table maps hash to sector.
`mgs_zmovie_table.py` is the adjuster. No further work needed.

## 3. Smaller items

- `radio` span byte: `mgs_stage_offsets.py` preserves it unless `--radio-sizes`
  is supplied. Wire call sizes through from the RADIO.DAT recompiler so it can
  be recomputed properly.
- This project is not a git repo. `git init` would make changes reviewable.
- `scan_results/` was generated before the index existed. The scanners produce
  identical output, so the files are still valid, but they are not reproducible
  from a script that records which source tree they came from.
