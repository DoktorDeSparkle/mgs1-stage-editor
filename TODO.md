# Action Items

## 1. VOX adjusters miss `sound -g` (game-over vox)

**Status:** fixed in this repo's scanner (`mgs_stage_refs.py` now reports `sound -g`
as a `vox` reference with `extra["option"] == "g"`; usa-d1 finds 2300, matching
the original count). Identity, shift and blast-radius tests pass on jpn-d1 and usa-d1.

**Still open:** the older tools in `mgs1-undub` (`myScripts/StageDirTools/voxOffsetAdjuster.py`
and the Qt GUI's VOX pass) scan only `50 76` and still miss `-g`. Port the
change there, or retire them in favour of `mgs_stage_offsets.py`.

**Also unverified:** `50 6f 06 0A` (`-o`) -- 50 hits in usa-d1, all in `.gcx`,
all one value (0x175BA). Identify the enclosing command before deciding whether
it needs patching.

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
