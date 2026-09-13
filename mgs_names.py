#!/usr/bin/env python3
"""
MGS1 file naming: name hashes, extension letters and the name dictionary.

Every file the game loads -- a STAGE.DIR TOC entry or a member of a .dar
archive -- is identified by two things, never by a full filename:

    id      GV_StrCode(basename), a 16-bit hash (src/libgv/strcode.c)
    ext     the first letter of the extension ('k' for .kmd, 'p' for .pcx)

A STAGE.DIR TOC entry adds a third byte, the load *region*, which says where
the file goes in memory (src/libfs/stageld.c, DATACNF_TAG):

    's'  .sound      overlay .bin and sound data (.wvx .efx .mdx)
    'r'  .resident   .dar archive kept for the whole session
    'n'  .nocache    .dar archive loaded per stage
    'c'  .cache      packed files, addressed by relative offset

The original filenames are not stored anywhere, so extraction names files
from a dictionary (names/joydict.txt, built from github.com/Joy-Division/JoyDict
by mgs_fetch_names.py) and falls back to the hex id.  Every dictionary entry is checked against its
hash on load, so a bad entry can never rename a file to something whose hash
differs from the id it replaces.

File lists (a stage's data.cnf, a dar folder's _dar.txt) hold one file per
line.  The id is GV_StrCode of the name's stem unless the line spells it out:

    scenerio.gcx            id = GV_StrCode("scenerio")
    ea54.gcx  id=ea54       hex fallback name, id given explicitly

A bare stem that looks like a hex id (``ab12.kmd``) is refused: it is
impossible to tell whether it means id 0xab12 or GV_StrCode("ab12"), and
guessing wrong gives the file an id nothing in the game asks for.
"""

import re
from pathlib import Path

DEFAULT_DICTIONARY = Path(__file__).resolve().parent / "names" / "joydict.txt"

# Extension letter -> extension.  Loader registrations are in libdg/dgd.c,
# libgcl/gcl_init.c, libhzd/hzd.c and Game/gamed.c; the sound letters are in
# libfs/stageld.c.  'm' is .mdx: it only ever occurs in the .sound region.
EXT_BY_LETTER = {
    "a": "azm", "b": "bin", "c": "con", "d": "dar", "e": "efx", "g": "gcx",
    "h": "hzm", "i": "img", "k": "kmd", "l": "lit", "m": "mdx", "n": "nar",
    "o": "oar", "p": "pcx", "r": "rar", "s": "sgt", "w": "wvx", "z": "zmd",
}
LETTER_BY_EXT = {ext: letter for letter, ext in EXT_BY_LETTER.items()}

REGION_SECTIONS = {
    "s": ".sound", "r": ".resident", "n": ".nocache", "c": ".cache",
}
REGION_BY_SECTION = {section: region for region, section in REGION_SECTIONS.items()}

C_TERMINATOR_LETTER = 0xFF

HEX_STEM = re.compile(r"[0-9a-f]{4}(_\d+)?")
_UNKNOWN_EXT = re.compile(r"x([0-9a-f]{2})")
_LIST_ID = re.compile(r"id=([0-9a-fA-F]{1,4})")


class FileListError(ValueError):
    """A file list line that cannot be turned into an (id, ext) safely."""


def strcode(name: str) -> int:
    """GV_StrCode: the 16-bit hash the game uses in place of a filename."""
    code = 0
    for byte in name.encode("ascii"):
        code = ((code >> 11) | (code << 5)) & 0xFFFF
        code = (code + byte) & 0xFFFF
    return code


def ext_name(letter: int) -> str:
    """Extension for an extension-letter byte (``x6d`` for unknown letters)."""
    return EXT_BY_LETTER.get(chr(letter), f"x{letter:02x}") if letter < 0x80 \
        else f"x{letter:02x}"


def ext_letter(ext: str) -> int:
    """Inverse of ext_name.  Raises FileListError for an extension it can't map."""
    if ext in LETTER_BY_EXT:
        return ord(LETTER_BY_EXT[ext])
    m = _UNKNOWN_EXT.fullmatch(ext)
    if m:
        return int(m.group(1), 16)
    raise FileListError(f"unknown extension '.{ext}' (known: "
                        f"{', '.join(sorted(LETTER_BY_EXT))}, or xNN for a raw letter)")


class NameTable:
    """(id, ext letter) -> original basename, from a JoyDict-style file.

    Lines look like ``00de.k|psycho.kmd``.  Entries whose name does not hash
    to their id are dropped.  Some ids have several candidate names (hash
    collisions); ``candidates`` returns all of them, best first.
    """

    def __init__(self):
        self._names = {}
        self.rejected = 0

    @classmethod
    def load(cls, path):
        table = cls()
        if path is None:
            return table
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "|" not in line:
                    continue
                key, name = line.split("|", 1)
                try:
                    hex_id, letter = key.split(".")
                    file_id = int(hex_id, 16)
                except ValueError:
                    table.rejected += 1
                    continue
                stem = name.rsplit(".", 1)[0]
                if len(letter) != 1 or not stem or strcode(stem) != file_id:
                    table.rejected += 1
                    continue
                stems = table._names.setdefault((file_id, ord(letter)), [])
                if stem not in stems:
                    stems.append(stem)
        return table

    def __len__(self):
        return len(self._names)

    def candidates(self, file_id, letter, hint=""):
        """Every name for (id, letter), best first.

        With a ``hint`` (the stage name), names that mention the stage win a
        collision: in stage d11c, ``11c_d1`` beats ``11a_d2``.  Otherwise
        dictionary order is kept.
        """
        stems = self._names.get((file_id, letter), [])
        if hint and len(stems) > 1:
            keys = {hint, hint[1:]} - {""}
            stems = sorted(stems, key=lambda st: not any(k in st for k in keys))
        return stems


def load_names(dictionary=DEFAULT_DICTIONARY, enabled=True):
    """Load the dictionary if names are wanted and it exists, else an empty table."""
    if not enabled or dictionary is None:
        return NameTable()
    path = Path(dictionary)
    if not path.exists():
        if Path(dictionary) != DEFAULT_DICTIONARY:
            raise FileNotFoundError(f"name dictionary not found: {path}")
        return NameTable()
    return NameTable.load(path)


class Namer:
    """Assigns unique filenames within one container (a stage or a .dar).

    Uniqueness is case-insensitive: JoyDict has names that differ only in case
    (``m07_wc_wash4`` / ``M07_wc_wash4`` in one .dar), and on a case-insensitive
    filesystem -- the macOS and Windows default -- writing both would silently
    leave one file holding the other's bytes.
    """

    def __init__(self, names: NameTable, hint=""):
        self.names = names
        self.hint = hint
        self.used = set()

    def name(self, file_id, letter):
        """Return (filename, id_is_explicit, note) for one entry."""
        ext = ext_name(letter)
        stems = self.names.candidates(file_id, letter, self.hint)
        stem = stems[0] if stems else f"{file_id:04x}"
        base, n = stem, 0
        while f"{stem}.{ext}".casefold() in self.used:
            n += 1
            stem = f"{base}_{n}"
        filename = f"{stem}.{ext}"
        self.used.add(filename.casefold())
        explicit = strcode(stem) != file_id or bool(HEX_STEM.fullmatch(stem))
        alts = stems[1:]
        note = f"also: {', '.join(a + '.' + ext for a in alts)}" if alts else ""
        return filename, explicit, note


def format_list_line(filename, file_id, explicit, note=""):
    line = filename
    if explicit:
        line = f"{line:<20} id={file_id:04x}"
    if note:
        line = f"{line:<28} # {note}"
    return line


def parse_list_line(line, where):
    """Parse one file-list line into (filename, id, ext letter).

    Returns None for blank and comment lines.  ``where`` prefixes errors.
    """
    text = line.split("#", 1)[0].strip()
    if not text:
        return None
    fields = text.split()
    filename = fields[0]
    explicit_id = None
    for field in fields[1:]:
        m = _LIST_ID.fullmatch(field)
        if not m:
            raise FileListError(f"{where}: unrecognised field '{field}' "
                                f"(expected id=XXXX)")
        explicit_id = int(m.group(1), 16)

    stem, _, ext = filename.rpartition(".")
    if not stem or not ext:
        raise FileListError(f"{where}: '{filename}' needs a name and an extension")
    try:
        letter = ext_letter(ext)
    except FileListError as e:
        raise FileListError(f"{where}: {e}") from None

    if explicit_id is None:
        if HEX_STEM.fullmatch(stem):
            raise FileListError(
                f"{where}: '{filename}' looks like a hex id. Write "
                f"'{filename} id={stem[:4]}' to keep that id, or "
                f"'{filename} id={strcode(stem):04x}' if it really is a name")
        try:
            file_id = strcode(stem)
        except UnicodeEncodeError:
            raise FileListError(f"{where}: '{filename}' is not ASCII") from None
    else:
        file_id = explicit_id
    return filename, file_id, letter
