"""Small, dependency-free helpers shared by scoring, reports and delivery.

The daily pipeline stores score responses for a long time.  These helpers keep
new V2 fields optional at every read boundary, so historical
``legacy_weighted_keyword_v1`` JSON can still be rendered, sorted and reviewed
without a data migration.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


LEGACY_WEIGHTED_KEYWORD_V1 = "legacy_weighted_keyword_v1"
CORE_RELEVANCE_V2 = "core_relevance_v2"
LEARNED_PREFERENCE_V1 = "learned_preference_v1"
WEIGHTED_KEYWORD_WITH_PENALTIES_V1 = "weighted_keyword_with_penalties_v1"
SUPPORTED_SCORE_STRATEGIES = frozenset(
    {
        LEGACY_WEIGHTED_KEYWORD_V1,
        CORE_RELEVANCE_V2,
        LEARNED_PREFERENCE_V1,
        WEIGHTED_KEYWORD_WITH_PENALTIES_V1,
    }
)


def normalized_term_key(value: Any) -> str:
    """Deterministic comparison key for a keyword or an author name.

    Case/whitespace/punctuation-insensitive exact matching, mirroring the
    expert-author check: similar-looking terms must not merge accidentally.
    """
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)


def compute_learned_adjustment(
    *,
    extracted_keywords: Sequence[str],
    author_names: Sequence[str],
    learned_terms: Dict[str, Dict[str, float]],
    configured_keywords: Iterable[str],
    dampening: float,
    term_weight_cap: float,
) -> Dict[str, Any]:
    """Apply the learned keyword/author library to one paper.

    Learned weights are deliberately weaker than directly configured ones:
    each term's net signal is clamped to ``±term_weight_cap`` and then scaled
    by ``dampening`` (< 1).  Terms already present as direct scoring keywords
    are skipped so a preference never double-counts a configured weight.
    Returns the total adjustment plus the matched terms for audit display.
    """
    keyword_map = {
        normalized_term_key(term): (term, float(weight or 0.0))
        for term, weight in (learned_terms.get("keyword") or {}).items()
        if isinstance(term, str) and term.strip()
    }
    author_map = {
        normalized_term_key(term): (term, float(weight or 0.0))
        for term, weight in (learned_terms.get("author") or {}).items()
        if isinstance(term, str) and term.strip()
    }
    configured_keys = {
        normalized_term_key(keyword)
        for keyword in configured_keywords
        if isinstance(keyword, str) and keyword.strip()
    }

    def effective(raw_weight: float) -> float:
        clamped = max(-term_weight_cap, min(term_weight_cap, raw_weight))
        return clamped * dampening

    matched_keywords: List[str] = []
    matched_authors: List[str] = []
    contributions: Dict[str, float] = {}

    for keyword in extracted_keywords:
        key = normalized_term_key(keyword)
        if not key or key in configured_keys:
            continue
        entry = keyword_map.get(key)
        if entry is None:
            continue
        contribution = effective(entry[1])
        if contribution:
            matched_keywords.append(entry[0])
            contributions[entry[0]] = contribution

    for author in author_names:
        key = normalized_term_key(author)
        if not key:
            continue
        entry = author_map.get(key)
        if entry is None:
            continue
        contribution = effective(entry[1])
        if contribution:
            matched_authors.append(entry[0])
            contributions[entry[0]] = contribution

    return {
        "adjustment": math.fsum(contributions.values()),
        "keywords": matched_keywords,
        "authors": matched_authors,
        "contributions": contributions,
    }


def compute_zotero_ranking_adjustment(
    *,
    extracted_keywords: Sequence[str],
    author_names: Sequence[str],
    zotero_terms: Sequence[Mapping[str, Any]],
    configured_keywords: Iterable[str],
    time_weight_half_life_days: float = 365.0,
    dampening: float = 0.25,
    term_weight_cap: float = 2.0,
    adjustment_cap: float = 2.0,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Compute a bounded Zotero adjustment for ranking only.

    ``zotero_terms`` are source-aware library rows.  Their aggregate weight is
    optionally decayed by the age of the source paper.  Configured scoring
    keywords are skipped to prevent one concept from receiving both its direct
    score and a learned ranking nudge.  This helper has no qualification input
    or output, so callers cannot use the adjustment to change a pass decision.
    """
    try:
        dampening_value = float(dampening)
        term_cap_value = float(term_weight_cap)
        adjustment_cap_value = float(adjustment_cap)
        half_life = float(time_weight_half_life_days)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Zotero 排序权重配置必须是有限数字。") from exc
    if isinstance(dampening, bool) or not math.isfinite(dampening_value) or not 0 <= dampening_value <= 1:
        raise ValueError("Zotero 排序衰减必须在 0–1 之间。")
    if isinstance(term_weight_cap, bool) or not math.isfinite(term_cap_value) or term_cap_value <= 0:
        raise ValueError("Zotero 单项权重上限必须大于 0。")
    if isinstance(adjustment_cap, bool) or not math.isfinite(adjustment_cap_value) or adjustment_cap_value <= 0:
        raise ValueError("Zotero 排序调整上限必须大于 0。")
    if isinstance(time_weight_half_life_days, bool) or not math.isfinite(half_life) or half_life < 0:
        raise ValueError("Zotero 时间权重半衰期不能为负数。")
    dampening = dampening_value
    term_weight_cap = term_cap_value
    adjustment_cap = adjustment_cap_value

    configured_keys = {
        normalized_term_key(term)
        for term in configured_keywords
        if isinstance(term, str) and term.strip()
    }
    keyword_keys = {
        normalized_term_key(term)
        for term in extracted_keywords
        if isinstance(term, str) and term.strip()
    }
    author_keys = {
        normalized_term_key(term)
        for term in author_names
        if isinstance(term, str) and term.strip()
    }
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)

    contributions: Dict[str, float] = {}
    matched_keywords: list[str] = []
    matched_authors: list[str] = []
    weighted_terms: Dict[tuple[str, str], tuple[str, float]] = {}
    for entry in zotero_terms:
        if not isinstance(entry, Mapping):
            continue
        term = entry.get("term")
        term_type = entry.get("term_type", "keyword")
        key = normalized_term_key(term)
        if not key or term_type not in {"keyword", "author"}:
            continue
        if term_type == "keyword":
            if key not in keyword_keys or key in configured_keys:
                continue
        elif key not in author_keys:
            continue
        identity = (key, str(term_type))

        raw_weight = finite_score_or_none(entry.get("weight"))
        if raw_weight is None or raw_weight == 0:
            continue
        age_factor = 1.0
        observed_at = entry.get("observed_at")
        if half_life > 0 and isinstance(observed_at, str) and observed_at.strip():
            try:
                observed = datetime.fromisoformat(observed_at.strip().replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
                age_days = max(0.0, (current - observed.astimezone(timezone.utc)).total_seconds() / 86400.0)
                age_factor = 0.5 ** (age_days / half_life)
            except (TypeError, ValueError, OverflowError):
                # Missing/legacy dates do not get an invented age penalty.
                age_factor = 1.0
        previous_term, previous_weight = weighted_terms.get(identity, (str(term), 0.0))
        weighted_terms[identity] = (previous_term, previous_weight + raw_weight * age_factor)

    for (_key, term_type), (term, raw_weight) in weighted_terms.items():
        weighted = max(-term_weight_cap, min(term_weight_cap, raw_weight))
        contribution = weighted * dampening
        if not contribution:
            continue
        contributions[f"{term_type}:{term}"] = contribution
        if term_type == "keyword":
            matched_keywords.append(term)
        else:
            matched_authors.append(term)

    total = math.fsum(contributions.values())
    total = max(-adjustment_cap, min(adjustment_cap, total))
    return {
        "adjustment": total,
        "keywords": matched_keywords,
        "authors": matched_authors,
        "contributions": contributions,
    }


def finite_score_or_none(value: Any) -> Optional[float]:
    """Return a finite numeric score, treating absent/invalid values as absent."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def response_strategy_id(response: Any) -> str:
    """Return a persisted strategy id, defaulting legacy rows safely."""
    value = getattr(response, "strategy_id", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return LEGACY_WEIGHTED_KEYWORD_V1


def uses_core_relevance_v2(response: Any) -> bool:
    """Whether a response has V2 qualification semantics."""
    return response_strategy_id(response) == CORE_RELEVANCE_V2


def ranking_score_for(response: Any) -> float:
    """Return the stable sort key for a score response.

    New responses provide ``ranking_score`` explicitly.  Old SQLite rows and
    third-party renderer fixtures only have ``total_score``; retaining that
    fallback is essential for backwards-compatible history hydration.
    """
    ranking = finite_score_or_none(getattr(response, "ranking_score", None))
    if ranking is not None:
        return ranking
    legacy_total = finite_score_or_none(getattr(response, "total_score", None))
    return legacy_total if legacy_total is not None else 0.0


def qualification_score_for(response: Any) -> float:
    """Return the score that controls a relevance decision.

    In V2 this is content-only ``relevance_score``.  Legacy history did not
    persist such a field, so its original total remains the correct fallback.
    """
    relevance = finite_score_or_none(getattr(response, "relevance_score", None))
    if relevance is not None:
        return relevance
    legacy_total = finite_score_or_none(getattr(response, "total_score", None))
    return legacy_total if legacy_total is not None else 0.0


def optional_score_value(response: Any, field_name: str) -> Optional[float]:
    """Read an optional finite response field without conflating ``None`` and 0."""
    return finite_score_or_none(getattr(response, field_name, None))


def qualification_threshold_for(response: Any) -> float:
    """Return the persisted qualification threshold with legacy fallback."""
    threshold = finite_score_or_none(getattr(response, "qualification_threshold", None))
    if threshold is not None:
        return threshold
    passing = finite_score_or_none(getattr(response, "passing_score", None))
    return passing if passing is not None else 0.0
