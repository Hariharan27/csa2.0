"""Rating rules. The only place that decides a rating level and confidence (FR-RAT-01).

The AI finds signs and quotes; this module turns them into a level by fixed rules, so
the same signs always give the same level. Change a threshold here and bump
RULES_VERSION, so stored ratings show which rules made them.

Signs come from the FRS ("Strong signs" and "Supporting signs"), adapted to one call.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from csa.models import Confidence, RatingLevel

RULES_VERSION = "1"


class Weight(str, Enum):
    STRONG = "strong"          # any one can raise the level
    SUPPORTING = "supporting"  # raise the level together
    POSITIVE = "positive"      # can offset a single supporting sign


@dataclass(frozen=True)
class Sign:
    name: str
    weight: Weight
    meaning: str


SIGNS: dict[str, Sign] = {s.name: s for s in (
    # Strong (FRS)
    Sign("repeat_complaint", Weight.STRONG,
         "The client raises an issue and says it was raised before."),
    Sign("senior_escalation", Weight.STRONG,
         "The client brings in, copies or threatens to involve a senior person."),
    Sign("other_vendor", Weight.STRONG,
         "The client mentions other vendors, alternatives or doing it in-house."),
    Sign("corrects_minutes", Weight.STRONG,
         "The client says our notes, minutes or summary are wrong."),
    Sign("cancels_no_new_date", Weight.STRONG,
         "The client cancels or postpones a meeting or milestone with no new date."),
    # Supporting (FRS, single-call form)
    Sign("frustration", Weight.SUPPORTING,
         "The client's words show annoyance or disappointment."),
    Sign("delivery_doubt", Weight.SUPPORTING,
         "The client doubts we can deliver on time or to the quality needed."),
    Sign("missed_commitment", Weight.SUPPORTING,
         "The client says we missed a promise, date or follow-up."),
    Sign("deadline_pressure", Weight.SUPPORTING,
         "The client presses hard on a date or urgency."),
    Sign("unanswered_question", Weight.SUPPORTING,
         "The client asks something that was not answered in the call."),
    # Positive
    Sign("praise", Weight.POSITIVE,
         "The client praises the team or the work."),
    Sign("satisfaction", Weight.POSITIVE,
         "The client says they are happy with progress or a result."),
    Sign("future_work", Weight.POSITIVE,
         "The client talks about future work, next phases or extending."),
)}


@dataclass(frozen=True)
class Thresholds:
    # Level
    strong_for_high_risk: int = 2          # distinct strong signs alone
    supporting_with_one_strong: int = 2    # 1 strong + this many supporting -> high risk
    supporting_for_concerned: int = 3      # no strong sign
    positive_to_offset_one: int = 2        # cancels a lone supporting sign
    # Confidence
    min_client_words: int = 50             # below this: low confidence
    min_client_words_to_rate: int = 15     # below this: refuse to rate


THRESHOLDS = Thresholds()


def counts(sign_names: list[str]) -> dict[Weight, int]:
    """Distinct signs per weight. The same sign twice counts once."""
    distinct = set(sign_names)
    return {w: sum(1 for n in distinct if SIGNS[n].weight is w) for w in Weight}


def decide_level(sign_names: list[str], t: Thresholds = THRESHOLDS) -> RatingLevel:
    c = counts(sign_names)
    strong, supporting, positive = c[Weight.STRONG], c[Weight.SUPPORTING], c[Weight.POSITIVE]
    if strong >= t.strong_for_high_risk:
        return RatingLevel.HIGH_RISK
    if strong == 1:
        if supporting >= t.supporting_with_one_strong:
            return RatingLevel.HIGH_RISK
        return RatingLevel.CONCERNED
    if supporting >= t.supporting_for_concerned:
        return RatingLevel.CONCERNED
    if supporting == 1 and positive >= t.positive_to_offset_one:
        return RatingLevel.NO_WARNING
    if supporting >= 1:
        return RatingLevel.WATCH
    return RatingLevel.NO_WARNING


def decide_confidence(client_words: int, unknown_words: int, sources: set[str],
                      t: Thresholds = THRESHOLDS) -> Confidence:
    """FR-RAT-05: a rating from calls alone is never High."""
    if client_words < t.min_client_words or unknown_words > client_words:
        return Confidence.LOW
    if sources <= {"call"}:
        return Confidence.MEDIUM
    return Confidence.HIGH
