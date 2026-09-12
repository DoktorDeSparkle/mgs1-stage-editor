"""Validate matching results against ground truth from jsonTools.py.

NOTE: The ground truth is an ordinal zip (Nth JPN call paired with Nth USA call)
which is known to be incorrect for many pairs (41+ have frequency mismatches).
We separate validation into freq-valid and freq-invalid subsets.
"""

import re


def load_ground_truth(path=None):
    """Parse the zippedOffsets from jsonTools.py.

    Returns dict mapping USA_offset(int) -> JPN_offset(int).
    """
    if path is None:
        path = "../mgs1-undub/myScripts/jsonTools.py"

    with open(path) as f:
        content = f.read()

    pattern = r"\{'(\d+)'\s*:\s*'(\d+)'\}"
    pairs = re.findall(pattern, content)

    usa_to_jpn = {}
    for usa_str, jpn_str in pairs:
        usa_to_jpn[int(usa_str)] = int(jpn_str)

    return usa_to_jpn


def validate_matches(matches, ground_truth_path=None, jpn_fps=None, usa_fps=None):
    """Validate matches against ground truth.

    Args:
        matches: list of CallMatch objects
        ground_truth_path: path to jsonTools.py
        jpn_fps: optional dict of JPN fingerprints (for freq checking)
        usa_fps: optional dict of USA fingerprints (for freq checking)

    Returns dict with validation stats.
    """
    gt = load_ground_truth(ground_truth_path)

    # Invert to JPN->USA
    gt_jpn_to_usa = {v: k for k, v in gt.items()}

    # Classify GT pairs by freq validity
    freq_valid_gt = {}
    freq_invalid_gt = {}
    if jpn_fps and usa_fps:
        for usa_off, jpn_off in gt.items():
            jp = jpn_fps.get(jpn_off)
            up = usa_fps.get(usa_off)
            if jp and up and jp.freq == up.freq:
                freq_valid_gt[usa_off] = jpn_off
            else:
                freq_invalid_gt[usa_off] = jpn_off
    else:
        freq_valid_gt = gt

    freq_valid_jpn_to_usa = {v: k for k, v in freq_valid_gt.items()}

    true_positives = []
    false_positives = []

    for m in matches:
        expected_usa = freq_valid_jpn_to_usa.get(m.jpn_offset)
        if expected_usa is not None:
            if expected_usa == m.usa_offset:
                true_positives.append(m.to_dict())
            else:
                false_positives.append({
                    **m.to_dict(),
                    "expected_usa_offset": expected_usa,
                })
        else:
            # Check if our USA offset has a freq-valid GT partner that isn't our JPN
            expected_jpn = freq_valid_gt.get(m.usa_offset)
            if expected_jpn is not None and expected_jpn != m.jpn_offset:
                false_positives.append({
                    **m.to_dict(),
                    "expected_jpn_offset": expected_jpn,
                })

    # False negatives: freq-valid GT pairs we didn't match
    matched_jpn_offsets = {m.jpn_offset for m in matches}
    matched_usa_offsets = {m.usa_offset for m in matches}
    false_negatives = []
    for usa_off, jpn_off in freq_valid_gt.items():
        if jpn_off not in matched_jpn_offsets and usa_off not in matched_usa_offsets:
            false_negatives.append({"jpn_offset": jpn_off, "usa_offset": usa_off})

    n_valid = len(freq_valid_gt)
    return {
        "ground_truth_total": len(gt),
        "ground_truth_freq_valid": n_valid,
        "ground_truth_freq_invalid": len(freq_invalid_gt),
        "true_positives": len(true_positives),
        "false_positives": len(false_positives),
        "false_negatives": len(false_negatives),
        "precision": len(true_positives) / max(1, len(true_positives) + len(false_positives)),
        "recall": len(true_positives) / max(1, n_valid),
        "false_positive_details": false_positives[:20],
        "false_negative_sample": false_negatives[:20],
    }
