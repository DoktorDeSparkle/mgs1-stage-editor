#!/usr/bin/env python3
"""
MGS1 STAGE.DIR Round-Trip Test
Extracts a STAGE.DIR, recompiles it, and compares SHA-256 hashes.

Usage:
  python3 mgs_stage_test.py <STAGE.DIR>

This will:
  1. Extract STAGE.DIR to a temp directory
  2. Recompile from the extracted files to STAGE_recompiled.DIR
  3. Also recompile in --raw mode to STAGE_raw_recompiled.DIR
  4. Compare SHA-256 hashes of all three files
  5. Report pass/fail
"""

import sys
import os
import hashlib
import tempfile
import shutil
from pathlib import Path


def sha256_file(filepath: str) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(8192)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def file_size(filepath: str) -> int:
    return os.path.getsize(filepath)


def run_test(stage_dir_path: str):
    """Run the full round-trip test."""
    if not os.path.isfile(stage_dir_path):
        print(f"ERROR: File not found: {stage_dir_path}")
        sys.exit(1)

    original_hash = sha256_file(stage_dir_path)
    original_size = file_size(stage_dir_path)
    print(f"Original STAGE.DIR:")
    print(f"  Path: {stage_dir_path}")
    print(f"  Size: {original_size} bytes")
    print(f"  SHA-256: {original_hash}")
    print()

    # Create temp directory for extraction
    tmpdir = tempfile.mkdtemp(prefix="mgs_test_")
    extract_dir = os.path.join(tmpdir, "extracted")
    recompiled_manifest = os.path.join(tmpdir, "STAGE_recompiled.DIR")
    recompiled_raw = os.path.join(tmpdir, "STAGE_raw_recompiled.DIR")

    try:
        # Import our tools
        script_dir = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, script_dir)

        # --- Step 1: Extract ---
        print("=" * 60)
        print("STEP 1: Extracting STAGE.DIR...")
        print("=" * 60)
        import mgs_stage_extract
        mgs_stage_extract.extract_stage_dir(stage_dir_path, extract_dir)
        print()

        # --- Step 2: Recompile from manifest ---
        print("=" * 60)
        print("STEP 2: Recompiling from manifest (individual files)...")
        print("=" * 60)
        import mgs_stage_recompile
        mgs_stage_recompile.recompile_stage_dir(
            extract_dir, recompiled_manifest, use_raw=False
        )
        print()

        # --- Step 3: Recompile from raw blobs ---
        print("=" * 60)
        print("STEP 3: Recompiling from raw stage blobs...")
        print("=" * 60)
        mgs_stage_recompile.recompile_stage_dir(
            extract_dir, recompiled_raw, use_raw=True
        )
        print()

        # --- Step 4: Compare hashes ---
        print("=" * 60)
        print("RESULTS")
        print("=" * 60)

        manifest_hash = sha256_file(recompiled_manifest)
        manifest_size = file_size(recompiled_manifest)
        raw_hash = sha256_file(recompiled_raw)
        raw_size = file_size(recompiled_raw)

        print(f"\n{'File':<35} {'Size':>12} {'SHA-256'}")
        print(f"{'-'*35} {'-'*12} {'-'*64}")
        print(f"{'Original':<35} {original_size:>12} {original_hash}")
        print(f"{'Recompiled (manifest)':<35} {manifest_size:>12} {manifest_hash}")
        print(f"{'Recompiled (raw)':<35} {raw_size:>12} {raw_hash}")

        print()

        # Check results
        all_pass = True

        if manifest_hash == original_hash:
            print("✓ MANIFEST recompile: EXACT MATCH")
        else:
            print("✗ MANIFEST recompile: MISMATCH")
            print(f"  Size diff: {manifest_size - original_size:+d} bytes")
            all_pass = False

        if raw_hash == original_hash:
            print("✓ RAW recompile: EXACT MATCH")
        else:
            print("✗ RAW recompile: MISMATCH")
            print(f"  Size diff: {raw_size - original_size:+d} bytes")
            all_pass = False

        if manifest_hash == raw_hash:
            print("✓ Both recompilations produce identical output")
        else:
            print("✗ Manifest and raw recompilations differ")
            all_pass = False

        print()
        if all_pass:
            print("🎉 ALL TESTS PASSED - Perfect round-trip!")
        else:
            print("⚠  TESTS FAILED - Run mgs_stage_diff.py to diagnose differences")
            print(f"  Original:   {stage_dir_path}")
            print(f"  Manifest:   {recompiled_manifest}")
            print(f"  Raw:        {recompiled_raw}")

            # Copy recompiled files to working directory for inspection
            shutil.copy2(recompiled_manifest, "./STAGE_recompiled.DIR")
            shutil.copy2(recompiled_raw, "./STAGE_raw_recompiled.DIR")
            print(f"\n  Copies saved to current directory for diff analysis.")

        return all_pass

    finally:
        # Clean up temp directory
        # Keep it around if tests failed so user can inspect
        if all_pass:
            shutil.rmtree(tmpdir, ignore_errors=True)
        else:
            print(f"\n  Temp directory preserved: {tmpdir}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <STAGE.DIR>")
        print(f"  Runs a round-trip test: extract → recompile → hash compare")
        sys.exit(1)

    success = run_test(sys.argv[1])
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
