import re
from pathlib import Path

import pytest

from csa.analysis import rules
from csa.models import Confidence, RatingLevel as L

SKILL = Path(__file__).parent.parent / "skills" / "csa-call-sentiment" / "SKILL.md"


@pytest.mark.parametrize("signs,level", [
    ([], L.NO_WARNING),
    (["praise", "future_work"], L.NO_WARNING),
    (["frustration"], L.WATCH),
    (["frustration", "praise", "satisfaction"], L.NO_WARNING),   # lone supporting offset
    (["frustration", "deadline_pressure", "praise", "satisfaction"], L.WATCH),
    (["frustration", "deadline_pressure"], L.WATCH),
    (["frustration", "deadline_pressure", "delivery_doubt"], L.CONCERNED),
    (["other_vendor"], L.CONCERNED),
    (["other_vendor", "praise", "satisfaction", "future_work"], L.CONCERNED),  # positive never offsets strong
    (["other_vendor", "frustration"], L.CONCERNED),
    (["other_vendor", "frustration", "delivery_doubt"], L.HIGH_RISK),
    (["other_vendor", "repeat_complaint"], L.HIGH_RISK),
])
def test_level_matrix(signs, level):
    assert rules.decide_level(signs) is level


def test_same_sign_twice_counts_once():
    assert rules.decide_level(["other_vendor", "other_vendor"]) is L.CONCERNED
    assert rules.decide_level(["frustration"] * 5) is L.WATCH


def test_level_is_order_independent():
    a = ["frustration", "other_vendor", "delivery_doubt"]
    assert rules.decide_level(a) is rules.decide_level(list(reversed(a)))


@pytest.mark.parametrize("client,unknown,sources,expected", [
    (20, 0, {"call"}, Confidence.LOW),
    (200, 300, {"call"}, Confidence.LOW),
    (200, 0, {"call"}, Confidence.MEDIUM),
    (5000, 0, {"call"}, Confidence.MEDIUM),          # calls alone never high (FR-RAT-05)
    (200, 0, {"call", "email"}, Confidence.HIGH),
])
def test_confidence(client, unknown, sources, expected):
    assert rules.decide_confidence(client, unknown, sources) is expected


def test_skill_lists_exactly_the_rule_signs():
    text = SKILL.read_text(encoding="utf-8")
    in_tables = set(re.findall(r"^\| `([a-z_]+)` \|", text, flags=re.M))
    assert in_tables == set(rules.SIGNS)
