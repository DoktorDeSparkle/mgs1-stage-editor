#!/usr/bin/env python3
"""
Tests for --overlay folders (see mgs_stage_overlay.py).

  * a .dar member in an overlay builds the same STAGE.DIR as editing it in place
  * the extraction is left untouched and no temp tree is left behind
  * an overlay with no changes rebuilds the original byte for byte
  * refusals: layout files, files with no counterpart, empty files, missing folder

Usage:
  python3 mgs_stage_overlay_test.py STAGE.DIR
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mgs_stage_extract
import mgs_stage_overlay as ov
import mgs_stage_recompile as rc
from mgs_stage_test import quietly


def tree_digest(root):
    import hashlib
    h = hashlib.sha1()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    work = Path(tempfile.mkdtemp(prefix="mgs_overlay_test_"))
    fails = 0

    def check(ok, label):
        nonlocal fails
        print(("  ✓ " if ok else "  ✗ ") + label)
        fails += not ok

    try:
        ex = work / "ex"
        quietly(mgs_stage_extract.extract_stage_dir, str(src), str(ex),
                unpack_dars=True)
        member = next(ex.glob("stage_*/*.dar.d/*.pcx"), None) or \
            next(p for p in ex.glob("stage_*/*.dar.d/*") if p.name != "_dar.txt")
        rel = member.relative_to(ex)
        before = tree_digest(ex)

        overlay = work / "overlay"
        (overlay / rel).parent.mkdir(parents=True)
        (overlay / rel).write_bytes(member.read_bytes() + b"\x01" * 1000)

        out_ov, out_ip, out_id = work / "ov.DIR", work / "ip.DIR", work / "id.DIR"

        empty = work / "empty"
        empty.mkdir()
        tree, replaced = ov.apply_overlays(ex, [empty])
        quietly(rc.recompile_stage_dir, str(tree), str(out_id))
        shutil.rmtree(tree)
        check(out_id.read_bytes() == src.read_bytes(),
              "empty overlay rebuilds the original exactly")

        tree, replaced = ov.apply_overlays(ex, [overlay])
        quietly(rc.recompile_stage_dir, str(tree), str(out_ov))
        shutil.rmtree(tree)
        check(replaced == [str(rel)], "reports the replaced file")

        ip = work / "ex_inplace"
        shutil.copytree(ex, ip)
        (ip / rel).write_bytes((overlay / rel).read_bytes())
        quietly(rc.recompile_stage_dir, str(ip), str(out_ip))
        check(out_ov.read_bytes() == out_ip.read_bytes(),
              "overlay build equals the same edit made in place")
        check(out_ov.read_bytes() != src.read_bytes(), "edit changed the output")
        check(tree_digest(ex) == before, "extraction untouched")

        for label, rel_bad, content in [
                ("refuses data.cnf", Path(rel.parts[0]) / "data.cnf", b"x"),
                ("refuses a file with no counterpart",
                 Path(rel.parts[0]) / "no_such_file.bin", b"x"),
                ("refuses an empty file", rel, b"")]:
            bad = work / ("bad_" + label.split()[-1])
            (bad / rel_bad).parent.mkdir(parents=True, exist_ok=True)
            (bad / rel_bad).write_bytes(content)
            try:
                ov.apply_overlays(ex, [bad])[0]
                check(False, label)
            except ov.OverlayError:
                check(True, label)
        try:
            ov.apply_overlays(ex, [work / "missing"])
            check(False, "refuses a missing folder")
        except ov.OverlayError:
            check(True, "refuses a missing folder")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{'ALL TESTS PASSED' if not fails else str(fails) + ' FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
