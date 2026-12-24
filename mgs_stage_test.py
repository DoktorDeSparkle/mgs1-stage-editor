#!/usr/bin/env python3
"""
MGS1 STAGE.DIR Round-Trip Test
Extracts a STAGE.DIR, recompiles it every way, and compares SHA-256 hashes.

Usage:
  python3 mgs_stage_test.py <STAGE.DIR> [--keep]

This will:
  1. Round-trip every .dar archive in memory (mgs_dar.parse / build)
  2. Extract STAGE.DIR with dictionary names and every .dar unpacked
  3. Recompile from stages.txt + data.cnf (list mode, .dar packed from folders)
  4. Recompile from _manifest.json
  5. Recompile from _raw_stage.bin blobs
  6. Require all three to match the original byte for byte
"""

import argparse
import contextlib
import hashlib
import io
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mgs_dar
import mgs_stage_extract
import mgs_stage_recompile
from mgs_names import load_names
from mgs_stage_index import build_index


def sha256_file(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def quietly(fn, *args, **kwargs):
    """Run fn with stdout captured; return (result, captured text)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        result = fn(*args, **kwargs)
    return result, buf.getvalue()


def dar_round_trip(data: bytes):
    """Return (archives, members, failures) for every .dar in the archive."""
    archives = members = failures = 0
    for region in build_index(data):
        if region.ext != "dar":
            continue
        archives += 1
        blob = data[region.start:region.end]
        try:
            parsed = mgs_dar.parse(blob)
            members += len(parsed)
            if mgs_dar.build(parsed) != blob:
                raise mgs_dar.DarError("rebuild differs")
        except mgs_dar.DarError as e:
            failures += 1
            print(f"  ✗ {region.stage_name} {region.file_id:04x}.dar: {e}")
    return archives, members, failures


def run_test(stage_dir_path: str, keep=False):
    """Run the full round-trip test."""
    if not os.path.isfile(stage_dir_path):
        print(f"ERROR: File not found: {stage_dir_path}")
        sys.exit(1)

    with open(stage_dir_path, "rb") as f:
        data = f.read()
    original_hash = hashlib.sha256(data).hexdigest()
    print(f"Original: {stage_dir_path}")
    print(f"  {len(data)} bytes, SHA-256 {original_hash}\n")

    all_pass = True
    tmpdir = tempfile.mkdtemp(prefix="mgs_test_")
    extract_dir = os.path.join(tmpdir, "extracted")
    try:
        archives, members, failures = dar_round_trip(data)
        ok = failures == 0 and archives > 0
        all_pass &= ok
        print(f"{'✓' if ok else '✗'} .dar round-trip: {archives} archives, "
              f"{members} members, {failures} failures")

        _, log = quietly(mgs_stage_extract.extract_stage_dir, stage_dir_path,
                         extract_dir, names=load_names(), unpack_dars=True)
        warnings = [l for l in log.splitlines() if "WARNING" in l]
        for line in warnings:
            print(f"  {line.strip()}")
        all_pass &= not warnings
        print(f"{'✓' if not warnings else '✗'} extract (names, .dar unpacked): "
              f"{len(warnings)} warnings")

        results = {}
        for mode in ("list", "manifest", "raw"):
            out = os.path.join(tmpdir, f"STAGE_{mode}.DIR")
            try:
                quietly(mgs_stage_recompile.recompile_stage_dir, extract_dir,
                        out, mode=mode)
                results[mode] = sha256_file(out)
            except Exception as e:     # report and keep testing the other modes
                results[mode] = f"error: {e}"
            ok = results[mode] == original_hash
            all_pass &= ok
            print(f"{'✓' if ok else '✗'} {mode:<8} recompile: "
                  f"{'EXACT MATCH' if ok else results[mode]}")

        print()
        if all_pass:
            print("🎉 ALL TESTS PASSED - Perfect round-trip!")
        else:
            print("⚠  TESTS FAILED - run mgs_stage_diff.py on the outputs in "
                  f"{tmpdir}")
        return all_pass

    finally:
        if all_pass and not keep:
            shutil.rmtree(tmpdir, ignore_errors=True)
        else:
            print(f"\n  Temp directory preserved: {tmpdir}")


def main():
    parser = argparse.ArgumentParser(description="Extract → recompile → hash compare")
    parser.add_argument("stage_dir", help="Path to STAGE.DIR")
    parser.add_argument("--keep", action="store_true",
                        help="Keep the temp directory even when tests pass")
    args = parser.parse_args()
    sys.exit(0 if run_test(args.stage_dir, args.keep) else 1)


if __name__ == "__main__":
    main()
