"""Phase 1: Conservative deterministic matching.

Only matches calls with high confidence:
1. Identical offsets between JPN and USA (same freq required)
2. Singleton frequency groups (only 1 JPN and 1 USA call on that freq)
"""

import json
from .models import RadioCall, CallMatch


def load_scan_results(path):
    """Load radio call scan results JSON and return dict of offset -> RadioCall."""
    with open(path) as f:
        data = json.load(f)

    calls = {}
    for stage_id, stage_calls in data["by_stage"].items():
        for entry in stage_calls:
            offset = entry["radio_offset"]
            if offset not in calls:
                calls[offset] = RadioCall(
                    offset=offset,
                    freq=entry["freq"],
                    freq_name=entry["freq_name"],
                    stages=set(),
                )
            calls[offset].stages.add(stage_id)
    return calls


def run_phase1(jpn_calls, usa_calls, jpn_fps=None, usa_fps=None,
               jpn_scan_path=None, usa_scan_path=None, verbose=False):
    """Phase 1: Conservative matching.

    Returns (matches, unmatched_jpn_offsets, unmatched_usa_offsets).
    """
    matches = []
    matched_jpn = set()
    matched_usa = set()

    # Collect all known offsets (from scan + XML)
    all_jpn = set(jpn_calls.keys())
    all_usa = set(usa_calls.keys())
    if jpn_fps:
        all_jpn |= set(jpn_fps.keys())
    if usa_fps:
        all_usa |= set(usa_fps.keys())

    # Step 1: Match identical offsets (same byte position in both RADIO.DAT files)
    common = all_jpn & all_usa
    for offset in sorted(common):
        jpn_freq = _get_freq(offset, jpn_calls, jpn_fps)
        usa_freq = _get_freq(offset, usa_calls, usa_fps)
        if jpn_freq and usa_freq and jpn_freq == usa_freq:
            matches.append(CallMatch(
                jpn_offset=offset,
                usa_offset=offset,
                freq=_freq_to_int(jpn_freq),
                rank=1, score=1.0,
                phase=1,
                reasons=["identical_offset"],
            ))
            matched_jpn.add(offset)
            matched_usa.add(offset)
            if verbose:
                print(f"  P1-identical: offset {offset} freq={jpn_freq}")

    # Step 2: Singleton frequency groups
    if jpn_fps and usa_fps:
        from collections import defaultdict
        jpn_by_freq = defaultdict(list)
        for off, fp in jpn_fps.items():
            if off not in matched_jpn:
                jpn_by_freq[fp.freq].append(off)
        usa_by_freq = defaultdict(list)
        for off, fp in usa_fps.items():
            if off not in matched_usa:
                usa_by_freq[fp.freq].append(off)

        for freq in set(jpn_by_freq.keys()) & set(usa_by_freq.keys()):
            if len(jpn_by_freq[freq]) == 1 and len(usa_by_freq[freq]) == 1:
                j, u = jpn_by_freq[freq][0], usa_by_freq[freq][0]
                matches.append(CallMatch(
                    jpn_offset=j, usa_offset=u,
                    freq=_freq_to_int(freq),
                    rank=1, score=1.0,
                    phase=1,
                    reasons=["singleton_frequency"],
                ))
                matched_jpn.add(j)
                matched_usa.add(u)
                if verbose:
                    print(f"  P1-singleton: JPN {j} <-> USA {u} freq={freq}")

    unmatched_jpn = all_jpn - matched_jpn
    unmatched_usa = all_usa - matched_usa

    return matches, unmatched_jpn, unmatched_usa


def _get_freq(offset, calls, fps):
    """Get frequency for an offset from calls dict or fingerprints."""
    if offset in calls:
        return calls[offset].freq
    if fps and offset in fps:
        return fps[offset].freq
    return None


def _freq_to_int(freq):
    """Convert freq (int or string) to int code."""
    if isinstance(freq, int):
        return freq
    try:
        return int(float(freq) * 100)
    except (ValueError, TypeError):
        return 0
