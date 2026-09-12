"""Phase 2: Structural fingerprint matching using XML-extracted features.

Matching strategy:
1. Exact (freq, eval_cmd_multiset) — unique 1:1 matches → rank 1
2. Add vox_count / stage-set to disambiguate ties → rank 2-3
3. Remaining: weighted scoring, always assign best available match → rank 3-5
4. Cross-frequency fallback for anything truly unmatched → rank 5

No hard thresholds — every JPN call gets its best available match.
"""

from collections import defaultdict, Counter
from .models import CallMatch, score_to_rank


def run_phase2(jpn_fingerprints, usa_fingerprints, unmatched_jpn, unmatched_usa,
               jpn_calls, usa_calls, verbose=False):
    """Phase 2: Match remaining calls using structural fingerprints.

    Returns (new_matches, remaining_unmatched_jpn, remaining_unmatched_usa).
    """
    matches = []
    matched_jpn = set()
    matched_usa = set()

    # Step 1: Exact (freq, eval_cmd_multiset) unique 1:1
    _match_by_eval_multiset(jpn_fingerprints, usa_fingerprints,
                            unmatched_jpn, unmatched_usa,
                            matches, matched_jpn, matched_usa, verbose)

    # Step 2: (freq, eval_cmd_multiset, vox_count) unique 1:1
    remaining_jpn = unmatched_jpn - matched_jpn
    remaining_usa = unmatched_usa - matched_usa
    _match_by_eval_vox(jpn_fingerprints, usa_fingerprints,
                       remaining_jpn, remaining_usa,
                       jpn_calls, usa_calls,
                       matches, matched_jpn, matched_usa, verbose)

    # Step 3: Weighted scoring within freq groups — no threshold
    remaining_jpn = unmatched_jpn - matched_jpn
    remaining_usa = unmatched_usa - matched_usa
    _match_by_scoring(jpn_fingerprints, usa_fingerprints,
                      remaining_jpn, remaining_usa,
                      jpn_calls, usa_calls,
                      matches, matched_jpn, matched_usa,
                      same_freq_only=True, verbose=verbose)

    # Step 4: Cross-frequency fallback for anything still unmatched
    remaining_jpn = unmatched_jpn - matched_jpn
    remaining_usa = unmatched_usa - matched_usa
    if remaining_jpn and remaining_usa:
        _match_by_scoring(jpn_fingerprints, usa_fingerprints,
                          remaining_jpn, remaining_usa,
                          jpn_calls, usa_calls,
                          matches, matched_jpn, matched_usa,
                          same_freq_only=False, verbose=verbose)

    final_unmatched_jpn = unmatched_jpn - matched_jpn
    final_unmatched_usa = unmatched_usa - matched_usa

    return matches, final_unmatched_jpn, final_unmatched_usa


def _eval_multiset_key(fp):
    """Create a hashable key from a fingerprint's eval_cmds as a multiset."""
    return frozenset(Counter(fp.eval_cmds).items())


def _match_by_eval_multiset(jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
                            matches, matched_jpn, matched_usa, verbose):
    """Match by (freq, eval_cmd_multiset) where exactly one JPN and one USA share the key."""
    jpn_by_key = defaultdict(list)
    for off in unmatched_jpn:
        fp = jpn_fps.get(off)
        if fp is None or not fp.eval_cmds:
            continue
        key = (fp.freq, _eval_multiset_key(fp))
        jpn_by_key[key].append(off)

    usa_by_key = defaultdict(list)
    for off in unmatched_usa:
        fp = usa_fps.get(off)
        if fp is None or not fp.eval_cmds:
            continue
        key = (fp.freq, _eval_multiset_key(fp))
        usa_by_key[key].append(off)

    for key, jpn_offs in sorted(jpn_by_key.items()):
        usa_offs = usa_by_key.get(key)
        if usa_offs is None:
            continue
        if len(jpn_offs) == 1 and len(usa_offs) == 1:
            j, u = jpn_offs[0], usa_offs[0]
            if j in matched_jpn or u in matched_usa:
                continue
            freq_int = _freq_to_int(key[0])
            matches.append(CallMatch(
                jpn_offset=j, usa_offset=u, freq=freq_int,
                rank=1, score=1.0, phase=2,
                reasons=["exact_eval_multiset"],
            ))
            matched_jpn.add(j)
            matched_usa.add(u)
            if verbose:
                print(f"  P2-eval: JPN {j} <-> USA {u}")


def _match_by_eval_vox(jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
                       jpn_calls, usa_calls,
                       matches, matched_jpn, matched_usa, verbose):
    """Match by (freq, eval_multiset, vox_count) for disambiguation."""
    jpn_by_key = defaultdict(list)
    for off in unmatched_jpn:
        if off in matched_jpn:
            continue
        fp = jpn_fps.get(off)
        if fp is None:
            continue
        key = (fp.freq, _eval_multiset_key(fp), fp.vox_count)
        jpn_by_key[key].append(off)

    usa_by_key = defaultdict(list)
    for off in unmatched_usa:
        if off in matched_usa:
            continue
        fp = usa_fps.get(off)
        if fp is None:
            continue
        key = (fp.freq, _eval_multiset_key(fp), fp.vox_count)
        usa_by_key[key].append(off)

    for key, jpn_offs in sorted(jpn_by_key.items()):
        usa_offs = usa_by_key.get(key)
        if usa_offs is None:
            continue
        if len(jpn_offs) == 1 and len(usa_offs) == 1:
            j, u = jpn_offs[0], usa_offs[0]
            if j in matched_jpn or u in matched_usa:
                continue
            freq_int = _freq_to_int(key[0])
            matches.append(CallMatch(
                jpn_offset=j, usa_offset=u, freq=freq_int,
                rank=2, score=0.95, phase=2,
                reasons=["eval_multiset_vox_count"],
            ))
            matched_jpn.add(j)
            matched_usa.add(u)
            if verbose:
                print(f"  P2-eval-vox: JPN {j} <-> USA {u}")

        elif len(jpn_offs) == len(usa_offs):
            _disambiguate_by_stages(jpn_offs, usa_offs, key[0],
                                     jpn_calls, usa_calls,
                                     matches, matched_jpn, matched_usa, verbose)


def _disambiguate_by_stages(jpn_offs, usa_offs, freq_str,
                            jpn_calls, usa_calls,
                            matches, matched_jpn, matched_usa, verbose):
    """Within a group of same (freq, eval, vox), use stage overlap to match."""
    freq_int = _freq_to_int(freq_str)

    scores = {}
    for j in jpn_offs:
        j_stages = jpn_calls[j].stages if j in jpn_calls else set()
        for u in usa_offs:
            u_stages = usa_calls[u].stages if u in usa_calls else set()
            scores[(j, u)] = _jaccard(j_stages, u_stages)

    assigned_j = set()
    assigned_u = set()
    for (j, u), score in sorted(scores.items(), key=lambda x: -x[1]):
        if j in assigned_j or u in assigned_u:
            continue
        if j in matched_jpn or u in matched_usa:
            continue
        rank = score_to_rank(score)
        matches.append(CallMatch(
            jpn_offset=j, usa_offset=u, freq=freq_int,
            rank=rank, score=score, phase=2,
            reasons=[f"eval_vox_stage_jaccard_{score:.2f}"],
        ))
        matched_jpn.add(j)
        matched_usa.add(u)
        assigned_j.add(j)
        assigned_u.add(u)
        if verbose:
            print(f"  P2-stage: JPN {j} <-> USA {u} jaccard={score:.2f} rank={rank}")


def _match_by_scoring(jpn_fps, usa_fps, unmatched_jpn, unmatched_usa,
                      jpn_calls, usa_calls,
                      matches, matched_jpn, matched_usa,
                      same_freq_only=True, verbose=False):
    """Match by weighted multi-feature scoring. No hard threshold — always
    assigns best available match. Greedy mutual-best assignment."""
    # Build candidate lists
    jpn_list = []
    for off in unmatched_jpn:
        if off in matched_jpn:
            continue
        fp = jpn_fps.get(off)
        if fp is None:
            continue
        jpn_list.append(off)

    usa_list = []
    for off in unmatched_usa:
        if off in matched_usa:
            continue
        fp = usa_fps.get(off)
        if fp is None:
            continue
        usa_list.append(off)

    if not jpn_list or not usa_list:
        return

    # Compute full pairwise score matrix
    score_matrix = {}
    for jo in jpn_list:
        jp = jpn_fps[jo]
        j_stages = jpn_calls[jo].stages if jo in jpn_calls else set()
        j_freq = jp.freq
        for uo in usa_list:
            up = usa_fps[uo]
            u_freq = up.freq
            if same_freq_only and j_freq != u_freq:
                continue
            u_stages = usa_calls[uo].stages if uo in usa_calls else set()
            score = _compute_similarity(jp, up, j_stages, u_stages)
            # Penalize cross-freq matches
            if j_freq != u_freq:
                score *= 0.5
            score_matrix[(jo, uo)] = score

    # Greedy mutual best-match assignment — no threshold cutoff
    assigned_j = set()
    assigned_u = set()
    for (jo, uo), score in sorted(score_matrix.items(), key=lambda x: -x[1]):
        if jo in assigned_j or uo in assigned_u:
            continue
        if jo in matched_jpn or uo in matched_usa:
            continue

        # Check mutual best
        best_j = max((s for (j, u), s in score_matrix.items()
                     if j == jo and u not in assigned_u), default=0)
        best_u = max((s for (j, u), s in score_matrix.items()
                     if u == uo and j not in assigned_j), default=0)

        is_mutual_best = (score >= best_j and score >= best_u)

        jp = jpn_fps[jo]
        up = usa_fps[uo]
        freq_match = jp.freq == up.freq
        rank = score_to_rank(score, is_mutual_best=is_mutual_best)
        if not freq_match:
            rank = max(rank, 5)  # Cross-freq always uncertain
        if not is_mutual_best:
            rank = max(rank, 4)  # Non-mutual gets at least plausible

        freq_int = _freq_to_int(jp.freq)
        reason_parts = [f"weighted_score_{score:.3f}"]
        if not freq_match:
            reason_parts.append("cross_freq")
        if not is_mutual_best:
            reason_parts.append("not_mutual_best")

        matches.append(CallMatch(
            jpn_offset=jo, usa_offset=uo, freq=freq_int,
            rank=rank, score=score, phase=2,
            reasons=reason_parts,
        ))
        matched_jpn.add(jo)
        matched_usa.add(uo)
        assigned_j.add(jo)
        assigned_u.add(uo)
        if verbose:
            conf = {1:"exact",2:"strong",3:"probable",4:"plausible",5:"uncertain"}[rank]
            print(f"  P2-score: JPN {jo} <-> USA {uo} score={score:.3f} "
                  f"rank={rank}({conf})"
                  f"{' CROSS-FREQ' if not freq_match else ''}")


def _compute_similarity(fp_a, fp_b, stages_a, stages_b):
    """Compute weighted similarity between two fingerprints."""
    scores = []

    # Eval CMD multiset overlap (Jaccard on multiset)
    eval_a = Counter(fp_a.eval_cmds)
    eval_b = Counter(fp_b.eval_cmds)
    if eval_a or eval_b:
        intersection = sum((eval_a & eval_b).values())
        union = sum((eval_a | eval_b).values())
        eval_sim = intersection / union if union else 1.0
        scores.append((eval_sim, 4))
    else:
        scores.append((1.0, 1))  # Both empty — neutral

    # VOX count similarity
    max_v = max(fp_a.vox_count, fp_b.vox_count, 1)
    vox_sim = 1.0 - abs(fp_a.vox_count - fp_b.vox_count) / max_v
    scores.append((vox_sim, 2))

    # Stage set Jaccard
    stage_sim = _jaccard(stages_a, stages_b)
    scores.append((stage_sim, 3))

    # Special commands match
    cmd_a = Counter(fp_a.special_commands)
    cmd_b = Counter(fp_b.special_commands)
    if cmd_a or cmd_b:
        inter = sum((cmd_a & cmd_b).values())
        union = sum((cmd_a | cmd_b).values())
        cmd_sim = inter / union if union else 1.0
    else:
        cmd_sim = 1.0
    scores.append((cmd_sim, 1))

    total_w = sum(w for _, w in scores)
    return sum(s * w for s, w in scores) / total_w if total_w else 0


def _jaccard(a, b):
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _freq_to_int(freq_str):
    """Convert freq string like '140.85' to int like 14085."""
    try:
        return int(float(freq_str) * 100)
    except (ValueError, TypeError):
        return 0
