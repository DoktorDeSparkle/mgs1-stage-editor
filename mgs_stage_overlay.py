#!/usr/bin/env python3
"""
Overlay folders for STAGE.DIR rebuilds.

An overlay is a second directory that mirrors the layout of an extraction and
holds only the files you changed.  At recompile time its files replace the
extracted ones of the same relative path, and the extraction itself is never
modified, so the originals stay available for diffing and for starting over.

    extracted/                       overlay/
      stages.txt                       stage_041_s11g/
      stage_041_s11g/                    0000.dar.d/
        data.cnf                           ballhlf.pcx    <- replaces the member
        0000.dar.d/                      some_file.gcx    <- replaces the file
          ballhlf.pcx
        some_file.gcx

Rules (each one is refused rather than guessed at):
  * An overlay file must have a counterpart in the extraction.  Adding a file
    still means listing it in data.cnf in the extraction.
  * Layout and metadata files (stages.txt, data.cnf, _dar.txt, _manifest.json,
    _raw_stage.bin) can't be overlaid.
  * An overlay file may not be empty.
  * With several overlays the later one wins.

``apply_overlays`` builds a throwaway tree of symlinks and returns its path;
the recompiler runs on that tree unchanged.
"""

import os
import shutil
import tempfile
from pathlib import Path

PROTECTED = {"stages.txt", "data.cnf", "_dar.txt", "_manifest.json",
             "_raw_stage.bin", "_master_manifest.json"}


class OverlayError(Exception):
    pass


def _link_tree(src: Path, dst: Path):
    """Mirror src into dst as real directories holding symlinks to the files."""
    dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(src.iterdir()):
        target = dst / p.name
        if p.is_dir():
            _link_tree(p, target)
        else:
            target.symlink_to(p.resolve())


def apply_overlays(base: Path, overlays, scratch=None):
    """Return (tree, replaced) where tree is a temp dir to recompile from.

    ``replaced`` lists the relative paths that were overridden.  The caller
    removes ``tree`` with shutil.rmtree when done.
    """
    base = Path(base)
    tree = Path(tempfile.mkdtemp(prefix="mgs_overlay_", dir=scratch))
    try:
        _link_tree(base, tree)
        replaced = []
        for overlay in overlays:
            overlay = Path(overlay)
            if not overlay.is_dir():
                raise OverlayError(f"overlay folder not found: {overlay}")
            if overlay.resolve() == base.resolve():
                raise OverlayError(f"{overlay} is the extraction itself")
            for src in sorted(p for p in overlay.rglob("*") if p.is_file()):
                rel = src.relative_to(overlay)
                if any(part.startswith(".") for part in rel.parts) \
                        or rel.name.endswith(".bak"):
                    continue
                if rel.name in PROTECTED:
                    raise OverlayError(
                        f"{src}: {rel.name} describes the layout and can't be "
                        f"overlaid; edit it in the extraction")
                dst = tree / rel
                if not (dst.is_symlink() or dst.is_file()):
                    raise OverlayError(
                        f"{src}: nothing at {rel} in {base} to replace (add "
                        f"new files to the extraction and list them in data.cnf)")
                if src.stat().st_size == 0:
                    raise OverlayError(f"{src}: overlay file is empty")
                dst.unlink()
                dst.symlink_to(src.resolve())
                replaced.append(str(rel))
        return tree, replaced
    except BaseException:
        shutil.rmtree(tree, ignore_errors=True)
        raise
