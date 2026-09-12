"""Data models for radio call matching."""

from dataclasses import dataclass, field


# Confidence tiers — numeric rank (1=best) with descriptive names
CONFIDENCE_TIERS = {
    1: "exact",       # Identical offset or unique structural key
    2: "strong",      # Unique eval+vox+freq combo, or high weighted score
    3: "probable",    # Clear best match but some ambiguity
    4: "plausible",   # Best available match, weaker signals
    5: "uncertain",   # Weak match or cross-freq fallback — needs review
}


def score_to_rank(score, is_mutual_best=True, extra_signals=0):
    """Convert a similarity score (0-1) to a confidence rank (1-5)."""
    if score >= 0.95:
        return 1
    elif score >= 0.75:
        return 2
    elif score >= 0.5:
        return 3
    elif score >= 0.25 and is_mutual_best:
        return 4
    else:
        return 5


@dataclass
class RadioCall:
    """A radio call as referenced from stage GCL data."""
    offset: int           # Byte offset within RADIO.DAT
    freq: int             # Frequency code (e.g., 14085 = 140.85)
    freq_name: str        # Human-readable frequency name
    stages: set = field(default_factory=set)  # Stage IDs where this call appears

    @property
    def offset_hex(self):
        return f"0x{self.offset:06X}"


@dataclass
class CallFingerprint:
    """Structural fingerprint extracted from XML for a radio call."""
    offset: int
    freq: str                              # e.g. "140.15"
    length: int
    # Structural features
    condition_bytes: list = field(default_factory=list)
    eval_cmds: list = field(default_factory=list)
    rnd_swch_weights: list = field(default_factory=list)
    vox_count: int = 0
    subtitle_count: int = 0
    ani_face_codes: list = field(default_factory=list)
    special_commands: list = field(default_factory=list)
    subtitle_texts: list = field(default_factory=list)
    tree_shape: str = ""


@dataclass
class CallMatch:
    """A matched pair of JPN and USA radio calls."""
    jpn_offset: int
    usa_offset: int
    freq: int             # Frequency code
    rank: int             # 1-5 confidence rank (1=best)
    score: float          # Raw similarity score (0-1)
    phase: int            # Which phase produced this match (1, 2, or 3)
    reasons: list = field(default_factory=list)

    @property
    def confidence(self):
        return CONFIDENCE_TIERS.get(self.rank, "unknown")

    def to_dict(self):
        return {
            "jpn_offset": self.jpn_offset,
            "usa_offset": self.usa_offset,
            "freq": self.freq,
            "rank": self.rank,
            "confidence": self.confidence,
            "score": round(self.score, 4),
            "phase": self.phase,
            "reasons": self.reasons,
        }
