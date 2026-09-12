"""Phase 3: LLM-assisted matching for remaining unmatched calls."""

import json
import urllib.request
import urllib.error


DEFAULT_ENDPOINT = "http://10.0.3.1:11434"


def run_phase3(jpn_fingerprints, usa_fingerprints, unmatched_jpn, unmatched_usa,
               jpn_calls, usa_calls, endpoint=None, verbose=False):
    """Phase 3: Use LLM to match remaining calls by comparing subtitle text.

    Args:
        jpn_fingerprints: dict offset -> CallFingerprint
        usa_fingerprints: dict offset -> CallFingerprint
        unmatched_jpn: set of unmatched JPN offsets
        unmatched_usa: set of unmatched USA offsets
        jpn_calls: dict offset -> RadioCall
        usa_calls: dict offset -> RadioCall
        endpoint: LLM API endpoint URL
        verbose: print progress

    Returns (new_matches, remaining_unmatched_jpn, remaining_unmatched_usa).
    """
    from .models import CallMatch

    if endpoint is None:
        endpoint = DEFAULT_ENDPOINT

    matches = []
    matched_jpn = set()
    matched_usa = set()

    # Group by frequency for focused comparison
    jpn_by_freq = {}
    for off in sorted(unmatched_jpn):
        call = jpn_calls.get(off)
        freq = call.freq if call else 0
        jpn_by_freq.setdefault(freq, []).append(off)

    usa_by_freq = {}
    for off in sorted(unmatched_usa):
        call = usa_calls.get(off)
        freq = call.freq if call else 0
        usa_by_freq.setdefault(freq, []).append(off)

    for freq in sorted(set(jpn_by_freq.keys()) & set(usa_by_freq.keys())):
        jpn_offs = [o for o in jpn_by_freq[freq] if o not in matched_jpn]
        usa_offs = [o for o in usa_by_freq[freq] if o not in matched_usa]

        if not jpn_offs or not usa_offs:
            continue

        for jpn_off in jpn_offs:
            if jpn_off in matched_jpn:
                continue

            jpn_fp = jpn_fingerprints.get(jpn_off)
            if not jpn_fp or not jpn_fp.subtitle_texts:
                continue

            # Build candidate list
            candidates = []
            for usa_off in usa_offs:
                if usa_off in matched_usa:
                    continue
                usa_fp = usa_fingerprints.get(usa_off)
                if not usa_fp or not usa_fp.subtitle_texts:
                    continue
                candidates.append((usa_off, usa_fp.subtitle_texts))

            if not candidates:
                continue

            # Ask LLM
            result = _ask_llm(endpoint, jpn_fp.subtitle_texts, candidates, verbose)
            if result is not None:
                usa_off, confidence_str = result
                if usa_off not in matched_usa:
                    rank_map = {"high": 2, "medium": 3, "low": 4}
                    rank = rank_map.get(confidence_str, 4)
                    matches.append(CallMatch(
                        jpn_offset=jpn_off,
                        usa_offset=usa_off,
                        freq=freq,
                        rank=rank, score=0.8 if rank <= 2 else 0.5,
                        phase=3,
                        reasons=["llm_text_match"],
                    ))
                    matched_jpn.add(jpn_off)
                    matched_usa.add(usa_off)
                    if verbose:
                        print(f"  P3-llm: JPN {jpn_off} <-> USA {usa_off} "
                              f"conf={confidence_str}")

    final_unmatched_jpn = unmatched_jpn - matched_jpn
    final_unmatched_usa = unmatched_usa - matched_usa
    return matches, final_unmatched_jpn, final_unmatched_usa


def _ask_llm(endpoint, jpn_texts, candidates, verbose=False):
    """Query the LLM to find the best matching USA call for JPN text.

    Returns (usa_offset, confidence) or None.
    """
    # Format candidate texts
    candidate_descs = []
    for usa_off, texts in candidates:
        preview = " | ".join(texts[:3])
        if len(preview) > 200:
            preview = preview[:200] + "..."
        candidate_descs.append(f"  Offset {usa_off}: {preview}")

    jpn_preview = " | ".join(jpn_texts[:3])
    if len(jpn_preview) > 300:
        jpn_preview = jpn_preview[:300] + "..."

    prompt = (
        "You are matching Japanese and English radio call dialogue from "
        "Metal Gear Solid (PS1). Given a Japanese radio call and candidate "
        "English translations, identify which English call is the translation "
        "of the Japanese one.\n\n"
        f"Japanese text:\n  {jpn_preview}\n\n"
        f"English candidates:\n" + "\n".join(candidate_descs) + "\n\n"
        "Reply with ONLY a JSON object: {\"offset\": <number>, \"confidence\": \"high\"|\"medium\"|\"low\"}\n"
        "If none match, reply: {\"offset\": null, \"confidence\": \"none\"}"
    )

    payload = {
        "model": "gemma3:27b",
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": 0.1},
    }

    url = endpoint.rstrip("/") + "/api/chat"

    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read())

        content = result.get("message", {}).get("content", "")

        # Try to parse JSON from response
        # Handle markdown code blocks
        if "```" in content:
            content = content.split("```")[1]
            if content.startswith("json"):
                content = content[4:]

        parsed = json.loads(content.strip())
        offset = parsed.get("offset")
        confidence = parsed.get("confidence", "low")

        if offset is None or confidence == "none":
            return None

        # Validate offset is in our candidate list
        valid_offsets = {off for off, _ in candidates}
        if offset not in valid_offsets:
            return None

        return (offset, confidence)

    except (urllib.error.URLError, json.JSONDecodeError, KeyError, ValueError) as e:
        if verbose:
            print(f"  LLM error: {e}")
        return None


def export_unmatched(jpn_fingerprints, usa_fingerprints, unmatched_jpn, unmatched_usa,
                     jpn_calls, usa_calls):
    """Export unmatched calls as JSON for manual review.

    Returns a list of dicts with JPN text and candidate USA texts.
    """
    review_items = []
    for jpn_off in sorted(unmatched_jpn):
        jpn_fp = jpn_fingerprints.get(jpn_off)
        jpn_call = jpn_calls.get(jpn_off)

        item = {
            "jpn_offset": jpn_off,
            "freq": jpn_call.freq if jpn_call else None,
            "freq_name": jpn_call.freq_name if jpn_call else None,
            "jpn_texts": jpn_fp.subtitle_texts if jpn_fp else [],
            "candidates": [],
        }

        # Find same-freq USA candidates
        for usa_off in sorted(unmatched_usa):
            usa_call = usa_calls.get(usa_off)
            if jpn_call and usa_call and jpn_call.freq != usa_call.freq:
                continue
            usa_fp = usa_fingerprints.get(usa_off)
            item["candidates"].append({
                "usa_offset": usa_off,
                "usa_texts": usa_fp.subtitle_texts if usa_fp else [],
            })

        review_items.append(item)

    return review_items
