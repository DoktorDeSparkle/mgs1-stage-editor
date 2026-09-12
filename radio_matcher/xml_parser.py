"""Parse RADIO XML files to extract structural fingerprints for each call.

Key insight: the game logic tree structure (IF_CHECK nesting, EVAL_CMD content,
ANI_FACE codes) is IDENTICAL between JPN and USA. Only text/container lengths
differ. We extract version-invariant features as fingerprints.
"""

import xml.etree.ElementTree as ET
from .models import CallFingerprint


def parse_radio_xml(path):
    """Parse a RADIO XML file and return dict of offset -> CallFingerprint."""
    tree = ET.parse(path)
    root = tree.getroot()

    fingerprints = {}
    for call_elem in root.findall("Call"):
        offset = int(call_elem.get("offset"))
        fp = CallFingerprint(
            offset=offset,
            freq=call_elem.get("freq"),
            length=int(call_elem.get("length")),
        )
        _extract_features(call_elem, fp)
        # Build canonical tree shape
        fp.tree_shape = _build_tree_shape(call_elem)
        fingerprints[offset] = fp

    return fingerprints


def _extract_features(elem, fp):
    """Recursively extract structural features from a Call element."""
    for child in elem:
        tag = child.tag

        if tag == "IF_CHECK":
            content = child.get("content", "")
            if content:
                # Extract condition operands: strip ff10 + 2-byte length (8 chars)
                # and 80 + 2-byte THEN offset at end (6 chars)
                cond = _extract_condition_bytes(content)
                if cond:
                    fp.condition_bytes.append(cond)
            for sub in child:
                _extract_features(sub, fp)

        elif tag == "ELSE_IFS":
            content = child.get("content", "")
            if content:
                cond = _extract_condition_bytes(content)
                if cond:
                    fp.condition_bytes.append(cond)
            for sub in child:
                _extract_features(sub, fp)

        elif tag in ("ELSE", "THEN_DO"):
            for sub in child:
                _extract_features(sub, fp)

        elif tag == "EVAL_CMD":
            content = child.get("content", "")
            if content:
                fp.eval_cmds.append(content)

        elif tag == "RND_SWCH":
            content = child.get("content", "")
            if content:
                fp.rnd_swch_weights.append(content)
            for sub in child:
                _extract_features(sub, fp)

        elif tag == "VOX_CUES":
            fp.vox_count += 1
            for sub in child:
                if sub.tag == "SUBTITLE":
                    fp.subtitle_count += 1
                    text = sub.get("text", "")
                    if text:
                        fp.subtitle_texts.append(text)
                else:
                    _extract_features(sub, fp)

        elif tag == "ANI_FACE":
            face = child.get("face", "")
            anim = child.get("anim", "")
            if face:
                fp.ani_face_codes.append(f"{face}:{anim}")

        elif tag in ("ADD_FREQ", "MEM_SAVE", "ASK_USER", "MENU_EXP",
                      "SCREEN_EFFECT"):
            fp.special_commands.append(tag)
            for sub in child:
                _extract_features(sub, fp)

        elif tag == "RND_SWCH_CASE":
            fp.special_commands.append(tag)
            for sub in child:
                _extract_features(sub, fp)

        else:
            for sub in child:
                _extract_features(sub, fp)


def _extract_condition_bytes(content):
    """Extract version-invariant condition operands from IF_CHECK/ELSE_IFS content.

    The content format is:
      ff10 LLLL <condition_data> 80 LLLL  (IF_CHECK)
      ff11 LLLL                           (ELSE - container only)
      ff11 80 LLLL <condition_data> 80 LLLL (ELSE_IFS)

    We extract <condition_data> which contains the game-state checks and is
    identical between JPN and USA versions.
    """
    if len(content) < 12:
        return content  # Too short to parse, return as-is

    # Find the condition data between the header and the trailing 80XXXX
    # The header is: opcode(2 bytes) + length(2 bytes) = 8 hex chars
    # The trailer is: 80 + length(2 bytes) = 6 hex chars
    # But there might be multiple 80XX sequences for ELSE branches

    # Simple approach: strip first 8 chars and last 6 chars
    if content.startswith("ff10") or content.startswith("ff11"):
        middle = content[8:-6]
        if middle:
            return middle

    return content


def _build_tree_shape(elem):
    """Build a canonical tree shape string from an XML element.

    This captures the structural pattern (tag nesting, EVAL_CMD content,
    ANI_FACE codes) while ignoring text-dependent values like container
    lengths and subtitle content.

    The resulting string is identical between JPN and USA for the same call.
    """
    parts = []
    for child in elem:
        tag = child.tag
        if tag == "ANI_FACE":
            face = child.get("face", "")
            anim = child.get("anim", "")
            parts.append(f"AF({face}:{anim})")
        elif tag == "VOX_CUES":
            # Don't include subtitle count — differs between JPN/USA
            # due to text wrapping differences
            inner = _build_tree_shape(child)
            if inner:
                parts.append(f"VC({inner})")
            else:
                parts.append("VC")
        elif tag == "IF_CHECK":
            inner = _build_tree_shape(child)
            # Include condition operands
            cond = _extract_condition_bytes(child.get("content", ""))
            parts.append(f"IC[{cond}]{{{inner}}}")
        elif tag == "THEN_DO":
            inner = _build_tree_shape(child)
            parts.append(f"TD{{{inner}}}")
        elif tag == "ELSE":
            inner = _build_tree_shape(child)
            cond = _extract_condition_bytes(child.get("content", ""))
            parts.append(f"EL[{cond}]{{{inner}}}")
        elif tag == "ELSE_IFS":
            inner = _build_tree_shape(child)
            cond = _extract_condition_bytes(child.get("content", ""))
            parts.append(f"EI[{cond}]{{{inner}}}")
        elif tag == "EVAL_CMD":
            content = child.get("content", "")
            parts.append(f"EC({content})")
        elif tag == "RND_SWCH":
            inner = _build_tree_shape(child)
            content = child.get("content", "")
            parts.append(f"RS({content}){{{inner}}}")
        elif tag == "RND_SWCH_CASE":
            inner = _build_tree_shape(child)
            parts.append(f"RC{{{inner}}}")
        elif tag in ("ADD_FREQ", "MEM_SAVE", "ASK_USER", "MENU_EXP",
                      "SCREEN_EFFECT"):
            content = child.get("content", "")
            inner = _build_tree_shape(child)
            parts.append(f"{tag}({content}){{{inner}}}")
        elif tag == "SUBTITLE":
            pass  # Skip subtitles in shape
        else:
            inner = _build_tree_shape(child)
            parts.append(f"{tag}{{{inner}}}")

    return ",".join(parts)
