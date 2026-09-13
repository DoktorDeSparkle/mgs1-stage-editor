#!/usr/bin/env python3
"""
Edit and guard tests for list-mode recompiling (stages.txt / data.cnf / .dar.d).

mgs_stage_test.py proves an untouched extraction rebuilds exactly.  This proves
edits land where they should and nowhere else, and that every refusal in the
recompiler actually refuses:

  edits      grow a .cache file to an odd size, add a file, rename a file,
             edit a .dar member through its folder, edit a .dar directly,
             reorder and drop stages
  blast      after each edit, every other file in the stage (or every other
             stage) must be byte-identical and the TOC must only change where
             the edit says it should
  guards     bare hex name, unlisted file, missing file, empty file, .dar in
             .cache, duplicate cache id, bad section order, .dar and folder
             both edited, names differing only in case; *.bak is ignored
  --stage    a partial extraction refuses to recompile, and extracting one
             stage into an edited tree keeps its stages.txt
  legacy     a folder in mgs1-scripts extractDar.py naming packs to the
             original .dar

Usage:
  python3 mgs_stage_list_test.py STAGE.DIR [--keep]
"""

import argparse
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mgs_dar
import mgs_stage_extract
import mgs_stage_recompile as rc
from mgs_names import FileListError, load_names, strcode
from mgs_stage_index import index_stage, parse_master_toc
from mgs_stage_test import quietly

SECTOR = 0x800


class Checker:
    def __init__(self):
        self.failures = 0
        self.passes = 0

    def check(self, ok, label, detail=""):
        if ok:
            self.passes += 1
            print(f"  ✓ {label}")
        else:
            self.failures += 1
            print(f"  ✗ {label}{': ' + detail if detail else ''}")
        return ok


def stage_files(blob, name="stage"):
    """[(id, region, letter, bytes, is_c, rel_start)] for one stage blob."""
    out = []
    for r in index_stage(blob, name, 0, 0, len(blob)):
        out.append((r.file_id, r.family, r.type, blob[r.start:r.end],
                    r.is_c_family, r.start))
    return out


def cnf_lines(stage_dir):
    return (stage_dir / "data.cnf").read_text().splitlines()


def write_cnf(stage_dir, lines):
    (stage_dir / "data.cnf").write_text("\n".join(lines) + "\n")


def expect_refusal(c, label, stage_dir, needle):
    try:
        rc.build_stage_from_list(stage_dir)
    except (rc.StageBuildError, FileListError, mgs_dar.DarError) as e:
        return c.check(needle in str(e), f"refuses {label}",
                       f"wrong message: {e}")
    return c.check(False, f"refuses {label}", "built without complaint")


def pick_target(extract_dir):
    """A stage with a named .cache .kmd and an unpacked .dar holding a .pcx."""
    for line in (extract_dir / "stages.txt").read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        stage_dir = extract_dir / line.strip()
        lines = cnf_lines(stage_dir)
        section, kmd, dar = None, None, None
        for text in lines:
            if text.startswith("."):
                section = text
                continue
            name = text.split()[0] if text.strip() else ""
            if (section == ".cache" and name.endswith(".kmd") and "id=" not in text
                    and kmd is None):
                kmd = name
            if name.endswith(".dar") and dar is None:
                folder = mgs_dar.folder_for(stage_dir / name)
                if folder.is_dir() and any(p.suffix == ".pcx" for p in folder.iterdir()):
                    dar = name
        if kmd and dar:
            return stage_dir, kmd, dar
    raise SystemExit("no suitable target stage found")


def fresh_copy(src, work, tag):
    dst = work / f"{src.name}__{tag}"
    shutil.copytree(src, dst)
    return dst


def run(stage_dir_path, keep=False):
    c = Checker()
    tmp = Path(tempfile.mkdtemp(prefix="mgs_list_test_"))
    try:
        extract_dir = tmp / "extracted"
        quietly(mgs_stage_extract.extract_stage_dir, stage_dir_path,
                str(extract_dir), names=load_names(), unpack_dars=True)
        stage_dir, kmd, dar = pick_target(extract_dir)
        original, _ = rc.build_stage_from_list(stage_dir)
        orig_files = stage_files(original)
        print(f"Target stage {stage_dir.name}: {kmd}, {dar}\n")

        # -- grow a .cache file to an odd size ---------------------------------
        print("Edit: grow a .cache file by 3 bytes")
        work = fresh_copy(stage_dir, tmp, "grow")
        old = (work / kmd).read_bytes()
        (work / kmd).write_bytes(old + b"\xAB\xCD\xEF")
        blob, _ = rc.build_stage_from_list(work)
        files = stage_files(blob)
        target_id = strcode(kmd.rsplit(".", 1)[0])
        c.check(len(files) == len(orig_files), "entry count unchanged")
        c.check(all(f[5] % 4 == 0 for f in files if f[4]),
                "every .cache member starts on a 4-byte boundary")
        changed = [i for i, (a, b) in enumerate(zip(orig_files, files))
                   if a[:3] != b[:3] or a[3] != b[3]]
        idx = next(i for i, f in enumerate(orig_files)
                   if f[0] == target_id and f[1] == ord("c") and f[2] == ord("k"))
        c.check(changed == [idx], "only the grown file differs",
                f"changed entries {changed[:8]}")
        c.check(files[idx][3] == old + b"\xAB\xCD\xEF\x00",
                "grown file holds the new bytes plus 1 byte of padding")
        c.check(blob[0] == original[0] and
                struct.unpack_from("<H", blob, 2)[0] * SECTOR == len(blob),
                "header TOC-sector byte and stage sector count are consistent")

        # -- add a file ---------------------------------------------------------
        print("Edit: add a new .cache file by name")
        work = fresh_copy(stage_dir, tmp, "add")
        lines = cnf_lines(work)
        last_cache = max(i for i, l in enumerate(lines)
                         if l.split() and l.split()[0].endswith(".kmd"))
        lines.insert(last_cache + 1, "testmdl.kmd")
        write_cnf(work, lines)
        (work / "testmdl.kmd").write_bytes(old)
        files = stage_files(rc.build_stage_from_list(work)[0])
        new = [f for f in files if f[0] == strcode("testmdl")]
        c.check(len(files) == len(orig_files) + 1, "one more entry")
        c.check(len(new) == 1 and new[0][1] == ord("c") and new[0][2] == ord("k")
                and new[0][3] == old, "new entry has GV_StrCode id, .cache, .kmd, data")
        rest = [f[:4] for f in files if f[0] != strcode("testmdl")]
        c.check(rest == [f[:4] for f in orig_files], "every other entry unchanged")

        # -- rename a file -----------------------------------------------------
        print("Edit: rename a file")
        work = fresh_copy(stage_dir, tmp, "rename")
        lines = [("renamed1.kmd" if l.split() and l.split()[0] == kmd else l)
                 for l in cnf_lines(work)]
        write_cnf(work, lines)
        (work / kmd).rename(work / "renamed1.kmd")
        files = stage_files(rc.build_stage_from_list(work)[0])
        diffs = [(a[0], b[0]) for a, b in zip(orig_files, files) if a[:4] != b[:4]]
        c.check(diffs == [(target_id, strcode("renamed1"))],
                "only the renamed entry's id changes, to GV_StrCode of the new name",
                str(diffs[:4]))

        # -- edit a .dar member through its folder -----------------------------
        print("Edit: change one .dar member through its folder")
        work = fresh_copy(stage_dir, tmp, "darfolder")
        folder = mgs_dar.folder_for(work / dar)
        pcx = sorted(p for p in folder.iterdir() if p.suffix == ".pcx")[0]
        pdata = bytearray(pcx.read_bytes())
        pdata[-1] ^= 0xFF
        pcx.write_bytes(bytes(pdata))
        files = stage_files(rc.build_stage_from_list(work)[0])
        changed = [i for i, (a, b) in enumerate(zip(orig_files, files)) if a != b]
        dar_idx = [i for i, f in enumerate(orig_files) if f[2] == ord("d")]
        c.check(len(changed) == 1 and changed[0] in dar_idx,
                "only one .dar entry differs", str(changed))
        if len(changed) == 1:
            a = mgs_dar.parse(orig_files[changed[0]][3])
            b = mgs_dar.parse(files[changed[0]][3])
            member_diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
            c.check(len(a) == len(b) and len(member_diffs) == 1 and
                    b[member_diffs[0]][2] == bytes(pdata),
                    "only the edited member differs inside it")

        # -- edit the .dar directly, folder untouched --------------------------
        print("Edit: change the .dar file directly")
        work = fresh_copy(stage_dir, tmp, "darfile")
        raw = bytearray((work / dar).read_bytes())
        raw[-1] ^= 0xFF
        (work / dar).write_bytes(bytes(raw))
        blob, _ = rc.build_stage_from_list(work)
        c.check(any(f[3] == bytes(raw) for f in stage_files(blob)),
                "edited .dar is used when its folder is unchanged")

        # -- guards --------------------------------------------------------------
        print("Guards")
        work = fresh_copy(stage_dir, tmp, "both")
        (work / dar).write_bytes(bytes(raw))
        pcx = sorted(p for p in mgs_dar.folder_for(work / dar).iterdir()
                     if p.suffix == ".pcx")[0]
        pcx.write_bytes(bytes(pdata))
        expect_refusal(c, ".dar and its folder both edited", work, "both differ")

        work = fresh_copy(stage_dir, tmp, "hex")
        lines = cnf_lines(work)
        lines.insert(last_cache + 1, "ab12.kmd")
        write_cnf(work, lines)
        (work / "ab12.kmd").write_bytes(old)
        expect_refusal(c, "a bare hex-looking name", work, "looks like a hex id")

        work = fresh_copy(stage_dir, tmp, "unlisted")
        (work / "stray.kmd").write_bytes(old)
        expect_refusal(c, "an unlisted file", work, "not listed")

        work = fresh_copy(stage_dir, tmp, "missing")
        (work / kmd).unlink()
        expect_refusal(c, "a listed file that is missing", work, "listed but missing")

        work = fresh_copy(stage_dir, tmp, "empty")
        (work / kmd).write_bytes(b"")
        expect_refusal(c, "an empty file", work, "is empty")

        work = fresh_copy(stage_dir, tmp, "darcache")
        lines = [l for l in cnf_lines(work) if not (l.split() and l.split()[0] == dar)]
        lines.insert(last_cache, next(l for l in cnf_lines(work)
                                      if l.split() and l.split()[0] == dar))
        write_cnf(work, lines)
        expect_refusal(c, "a .dar in .cache", work, "can't go in .cache")

        work = fresh_copy(stage_dir, tmp, "dupid")
        lines = cnf_lines(work)
        lines.insert(last_cache + 1, f"clone.kmd id={target_id:04x}")
        write_cnf(work, lines)
        (work / "clone.kmd").write_bytes(old)
        expect_refusal(c, "a duplicate .cache id", work, "same id")

        work = fresh_copy(stage_dir, tmp, "order")
        write_cnf(work, cnf_lines(work) + [".nocache", "late.dar id=0000"])
        (work / "late.dar").write_bytes((work / dar).read_bytes())
        expect_refusal(c, "a section after .cache that isn't .sound", work,
                       "sections must run")

        work = fresh_copy(stage_dir, tmp, "case")
        lines = cnf_lines(work)
        lines.insert(last_cache + 1, kmd.upper().replace(".KMD", ".kmd"))
        write_cnf(work, lines)
        expect_refusal(c, "two names differing only in case", work, "listed twice")

        work = fresh_copy(stage_dir, tmp, "bak")
        (work / (kmd + ".bak")).write_bytes(old)
        try:
            ok = rc.build_stage_from_list(work)[0] == original
        except Exception as e:     # a refusal here is the failure being tested
            ok = False
        c.check(ok, "ignores *.bak backups left by in-place patchers")

        # -- legacy extractDar.py folder -----------------------------------------
        print("Legacy extractDar.py folder")
        legacy = tmp / "legacy"
        legacy.mkdir()
        dar_bytes = (stage_dir / dar).read_bytes()
        for i, (fid, letter, member) in enumerate(mgs_dar.parse(dar_bytes), 1):
            head = struct.pack("<HBB", fid, letter, 0)[::-1].hex()
            (legacy / f"{i:03}-{head}.pcx").write_bytes(member)
        members, _ = mgs_dar.read_folder(legacy)
        c.check(mgs_dar.build(members) == dar_bytes,
                "old NNN-XXXXXXXX.pcx folder packs to the original .dar")

        # -- reorder and drop stages ---------------------------------------------
        print("Edit: reorder and drop stages")
        with open(stage_dir_path, "rb") as f:
            src = f.read()
        src_stages = {name: src[start:end] for name, start, end in parse_master_toc(src)}
        list_path = extract_dir / "stages.txt"
        dirs = [l for l in list_path.read_text().splitlines()
                if l.strip() and not l.startswith("#")]
        new_dirs = [dirs[1], dirs[0]] + dirs[2:-1]
        list_path.write_text("\n".join(new_dirs) + "\n")
        out = tmp / "reordered.DIR"
        quietly(rc.recompile_stage_dir, str(extract_dir), str(out))
        built = out.read_bytes()
        toc = parse_master_toc(built)
        expect_names = [rc.STAGE_DIR_PREFIX.fullmatch(d).group(1) for d in new_dirs]
        c.check([n for n, _, _ in toc] == expect_names, "stage order follows stages.txt")
        c.check(struct.unpack_from("<I", built, 0)[0] == len(new_dirs) * 12,
                "master header is the new stage count x 12")
        c.check(all(built[s:e] == src_stages[n] for n, s, e in toc),
                "every stage block is byte-identical to the original")

        # -- single-stage extraction ---------------------------------------------
        print("--stage extraction")
        target_name = rc.STAGE_DIR_PREFIX.fullmatch(stage_dir.name).group(1)
        partial = tmp / "partial"
        quietly(mgs_stage_extract.extract_stage_dir, stage_dir_path, str(partial),
                names=load_names(), unpack_dars=True, stages={target_name})
        made = sorted(d.name for d in partial.iterdir() if d.is_dir())
        c.check(made == [stage_dir.name], "only the requested stage is written",
                str(made[:4]))
        c.check(rc.build_stage_from_list(partial / stage_dir.name)[0] == original,
                "it rebuilds identically to the same stage from a full extraction")
        try:
            quietly(rc.recompile_stage_dir, str(partial), str(tmp / "partial.DIR"))
            c.check(False, "recompiling a partial extraction refuses",
                    "built a partial STAGE.DIR")
        except rc.StageBuildError as e:
            c.check("not found" in str(e) and not (tmp / "partial.DIR").exists(),
                    "recompiling a partial extraction refuses", str(e))
        edited_list = list_path.read_text()
        quietly(mgs_stage_extract.extract_stage_dir, stage_dir_path,
                str(extract_dir), names=load_names(), unpack_dars=True,
                stages={target_name})
        c.check(list_path.read_text() == edited_list,
                "re-extracting one stage keeps an edited stages.txt")

    finally:
        print()
        if c.failures or keep:
            print(f"Temp directory preserved: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    print(f"{c.passes} passed, {c.failures} failed")
    return c.failures == 0


def main():
    parser = argparse.ArgumentParser(description="List-mode edit and guard tests")
    parser.add_argument("stage_dir", help="Path to STAGE.DIR")
    parser.add_argument("--keep", action="store_true", help="Keep the temp directory")
    args = parser.parse_args()
    sys.exit(0 if run(args.stage_dir, args.keep) else 1)


if __name__ == "__main__":
    main()
