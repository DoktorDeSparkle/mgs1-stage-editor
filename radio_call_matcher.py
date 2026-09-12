#!/usr/bin/env python3
"""Radio call matching pipeline: map JPN radio offsets to USA radio offsets.

3-phase matching:
  Phase 1: Deterministic (frequency + stage-set overlap from scan data)
  Phase 2: Structural fingerprinting (XML eval/condition/count matching)
  Phase 3: LLM-assisted text comparison (optional)
"""

import argparse
import json
import sys

from radio_matcher.models import CallMatch
from radio_matcher.stage_matcher import load_scan_results, run_phase1
from radio_matcher.xml_parser import parse_radio_xml
from radio_matcher.structural_matcher import run_phase2
from radio_matcher.llm_matcher import run_phase3, export_unmatched
from radio_matcher.validation import validate_matches


def main():
    parser = argparse.ArgumentParser(
        description="Match JPN and USA radio call offsets in MGS1 RADIO.DAT"
    )
    parser.add_argument("--jpn-scan", default="scan_results/radio_calls_jpn.json",
                        help="JPN stage scan results JSON")
    parser.add_argument("--usa-scan", default="scan_results/radio_calls_usa.json",
                        help="USA stage scan results JSON")
    parser.add_argument("--jpn-xml", default="../mgs1-undub/recompiledCallBins/RADIO-jpn-d1.xml",
                        help="JPN RADIO XML file")
    parser.add_argument("--usa-xml", default="../mgs1-undub/recompiledCallBins/RADIO-usa-d1.xml",
                        help="USA RADIO XML file")
    parser.add_argument("--output", "-o", default="radio_call_mapping.json",
                        help="Output JSON file")
    parser.add_argument("--validate", action="store_true",
                        help="Compare results against jsonTools.py ground truth")
    parser.add_argument("--ground-truth", default="../mgs1-undub/myScripts/jsonTools.py",
                        help="Path to jsonTools.py for ground truth validation")
    parser.add_argument("--phase", type=int, default=2, choices=[1, 2, 3],
                        help="Stop after phase N (default: 2)")
    parser.add_argument("--llm", action="store_true",
                        help="Enable Phase 3 LLM matching")
    parser.add_argument("--llm-endpoint", default=None,
                        help="Override LLM endpoint URL")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Print detailed matching info")
    args = parser.parse_args()

    # Load scan results
    print(f"Loading JPN scan: {args.jpn_scan}")
    jpn_calls = load_scan_results(args.jpn_scan)
    print(f"  {len(jpn_calls)} unique JPN radio offsets")

    print(f"Loading USA scan: {args.usa_scan}")
    usa_calls = load_scan_results(args.usa_scan)
    print(f"  {len(usa_calls)} unique USA radio offsets")

    # Always parse XML (needed for Phase 2 and validation)
    print(f"\nParsing JPN XML: {args.jpn_xml}")
    jpn_fps = parse_radio_xml(args.jpn_xml)
    print(f"  {len(jpn_fps)} JPN call fingerprints")

    print(f"Parsing USA XML: {args.usa_xml}")
    usa_fps = parse_radio_xml(args.usa_xml)
    print(f"  {len(usa_fps)} USA call fingerprints")

    all_matches = []

    # Phase 1: Conservative deterministic matching
    print("\n=== Phase 1: Deterministic Matching ===")
    p1_matches, unmatched_jpn, unmatched_usa = run_phase1(
        jpn_calls, usa_calls,
        jpn_fps=jpn_fps, usa_fps=usa_fps,
        verbose=args.verbose
    )
    all_matches.extend(p1_matches)
    print(f"  Phase 1 matches: {len(p1_matches)}")
    print(f"  Remaining: {len(unmatched_jpn)} JPN, {len(unmatched_usa)} USA")

    if args.validate:
        print("\n  Phase 1 validation:")
        v = validate_matches(all_matches, args.ground_truth, jpn_fps, usa_fps)
        _print_validation(v)

    # Phase 2: Structural fingerprint matching
    if args.phase >= 2:
        print("\n=== Phase 2: Structural Fingerprint Matching ===")
        p2_matches, unmatched_jpn, unmatched_usa = run_phase2(
            jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
            jpn_calls, usa_calls, verbose=args.verbose
        )
        all_matches.extend(p2_matches)
        print(f"  Phase 2 matches: {len(p2_matches)}")
        print(f"  Total matches: {len(all_matches)}")
        print(f"  Remaining: {len(unmatched_jpn)} JPN, {len(unmatched_usa)} USA")

        if args.validate:
            print("\n  Phase 1+2 validation:")
            v = validate_matches(all_matches, args.ground_truth, jpn_fps, usa_fps)
            _print_validation(v)

    # Phase 3: LLM-assisted matching
    if args.phase >= 3 and args.llm:
        print("\n=== Phase 3: LLM-Assisted Matching ===")
        p3_matches, unmatched_jpn, unmatched_usa = run_phase3(
            jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
            jpn_calls, usa_calls, endpoint=args.llm_endpoint,
            verbose=args.verbose
        )
        all_matches.extend(p3_matches)
        print(f"  Phase 3 matches: {len(p3_matches)}")
        print(f"  Total matches: {len(all_matches)}")
        print(f"  Remaining: {len(unmatched_jpn)} JPN, {len(unmatched_usa)} USA")

        if args.validate:
            print("\n  Full validation:")
            v = validate_matches(all_matches, args.ground_truth, jpn_fps, usa_fps)
            _print_validation(v)

    # Build output with text previews
    match_dicts = []
    for m in all_matches:
        d = m.to_dict()
        jp = jpn_fps.get(m.jpn_offset)
        up = usa_fps.get(m.usa_offset)
        if jp and jp.subtitle_texts:
            d["jpn_text_preview"] = jp.subtitle_texts[0][:80]
        if up and up.subtitle_texts:
            d["usa_text_preview"] = up.subtitle_texts[0][:80]
        match_dicts.append(d)

    output = {
        "metadata": {
            "matched": len(all_matches),
            "unmatched_jpn": len(unmatched_jpn),
            "unmatched_usa": len(unmatched_usa),
            "total_jpn": len(jpn_calls),
            "total_usa": len(usa_calls),
            "total_jpn_xml": len(jpn_fps),
            "total_usa_xml": len(usa_fps),
            "phases_run": args.phase,
        },
        "matches": match_dicts,
        "unmatched_jpn": sorted(unmatched_jpn),
        "unmatched_usa": sorted(unmatched_usa),
    }

    if args.validate:
        output["ordinal_zip_comparison"] = validate_matches(
            all_matches, args.ground_truth, jpn_fps, usa_fps
        )

    # Export unmatched for review
    if jpn_fps and (unmatched_jpn or unmatched_usa):
        review = export_unmatched(jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
                                  jpn_calls, usa_calls)
        output["unmatched_review"] = review

    with open(args.output, "w") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    print(f"\nOutput written to {args.output}")

    # Summary
    print(f"\n=== Summary ===")
    print(f"  Total matches: {len(all_matches)}")
    from radio_matcher.models import CONFIDENCE_TIERS
    by_rank = {}
    for m in all_matches:
        by_rank[m.rank] = by_rank.get(m.rank, 0) + 1
    for rank in sorted(by_rank):
        tier_name = CONFIDENCE_TIERS.get(rank, "?")
        print(f"    rank {rank} ({tier_name}): {by_rank[rank]}")
    by_phase = {}
    for m in all_matches:
        by_phase[m.phase] = by_phase.get(m.phase, 0) + 1
    for phase in sorted(by_phase):
        print(f"    phase {phase}: {by_phase[phase]}")
    print(f"  Unmatched: {len(unmatched_jpn)} JPN, {len(unmatched_usa)} USA")


def _print_validation(v):
    gt_valid = v.get('ground_truth_freq_valid', v['ground_truth_total'])
    gt_invalid = v.get('ground_truth_freq_invalid', 0)
    print(f"    Ordinal zip GT: {v['ground_truth_total']} total "
          f"({gt_valid} freq-valid, {gt_invalid} freq-invalid)")
    print(f"    Agreement with freq-valid GT: {v['true_positives']}/{gt_valid}")
    print(f"    Disagreements: {v['false_positives']}")
    print(f"    NOTE: GT is ordinal zip and known to be largely incorrect.")
    print(f"    Disagreements are expected — our matches are text-verified.")


if __name__ == "__main__":
    main()
