"""Rules learned from the PM's answers (FRS Rules tab, FR-GRP-05 and FR-GRP-12).

When the PM confirms or corrects a call's project, the rules that would have decided it
are saved: the client speakers, the title (unless generic) and the time slot. Rules are
never learned from unconfirmed guesses.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from csa.analysis.sides import norm_name
from csa.errors import CSAError
from csa.models import Meeting, Side
from csa.store import JsonStore, SaveResult

RULE_TYPES = ("speaker", "title", "slot")

# Titles that say nothing about the project; never learned or matched.
GENERIC_TITLES = frozenset({
    "", "untitled", "meeting", "call", "sync", "standup", "stand-up", "catch up", "catch-up",
    "check in", "check-in", "zoom meeting", "google meet", "microsoft teams meeting",
    "teams meeting", "huddle", "quick call", "1:1", "weekly", "daily",
})


def norm_title(title: str) -> str:
    return norm_name(title.strip("() "))


def is_generic_title(title: str) -> bool:
    return norm_title(title) in GENERIC_TITLES


def slot_of(start: datetime, tz: str) -> str:
    """'tue 11:00' style slot in the given time zone."""
    local = start.astimezone(ZoneInfo(tz))
    return f"{local:%a}".lower() + f" {local:%H:%M}"


def slot_minutes_apart(a: str, b: str) -> int | None:
    """Minutes between two slots on the same weekday, else None."""
    (da, ta), (db, tb) = a.split(" "), b.split(" ")
    if da != db:
        return None
    ha, ma = map(int, ta.split(":"))
    hb, mb = map(int, tb.split(":"))
    return abs((ha * 60 + ma) - (hb * 60 + mb))


@dataclass
class Rule:
    rule_type: str          # speaker | title | slot
    value: str              # normalized
    project_code: str
    series_id: str | None
    added_by: str | None
    added_on: str

    @property
    def rule_id(self) -> str:
        key = f"{self.rule_type}|{self.value}|{self.project_code}|{self.series_id or ''}"
        return hashlib.sha256(key.encode()).hexdigest()[:20]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def content_key(self) -> dict[str, Any]:
        data = self.to_dict()
        data.pop("added_on", None)
        data.pop("added_by", None)
        return data


def rules_from_assignment(meeting: Meeting, project_code: str, series_id: str | None,
                          added_by: str | None, tz: str, today: date | None = None) -> list[Rule]:
    on = (today or datetime.now(timezone.utc).date()).isoformat()
    rules: list[Rule] = []
    client_speakers = sorted({norm_name(t.speaker) for t in meeting.turns if t.side is Side.CLIENT}
                             | {norm_name(p.name) for p in meeting.participants
                                if p.side is Side.CLIENT})
    for name in client_speakers:
        rules.append(Rule("speaker", name, project_code, series_id, added_by, on))
    if not is_generic_title(meeting.title):
        rules.append(Rule("title", norm_title(meeting.title), project_code, series_id, added_by, on))
    rules.append(Rule("slot", slot_of(meeting.start_time, tz), project_code, series_id, added_by, on))
    return rules


class RuleStore:
    def __init__(self, root: Path):
        # added_on is excluded from comparison, so re-learning a known rule writes nothing.
        self._store = JsonStore(root, "rules", "added_on", ("added_on", "added_by"))

    def add(self, rules: list[Rule]) -> int:
        """Save rules; return how many were new."""
        return sum(1 for r in rules
                   if self._store.save("rule", r.rule_id, r) is SaveResult.CREATED)

    def load_all(self) -> list[Rule]:
        out = []
        for d in self._store.read_all():
            if d.get("rule_type") not in RULE_TYPES:
                raise CSAError(f"Saved rule has unknown type: {d.get('rule_type')!r}")
            out.append(Rule(d["rule_type"], d["value"], d["project_code"], d.get("series_id"),
                            d.get("added_by"), d.get("added_on", "")))
        return out
