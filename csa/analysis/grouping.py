"""Group a call into a project and recurring call (series). FR-GRP, CLAUDE.md step 3.

Signals are checked in order; the first that names exactly ONE project decides. A signal
that matches two projects is ambiguous and is skipped. With no decision the call is
Other: still captured, with up to two guesses for the PM.

  1. tag          "starting now" tag within 30 minutes of the call's start     high
  2. note_tag     #CODE in the PM's Wispr notes                               high
     title        project name in the call title (not a generic title)       high
  3. spoken_name  project name said by an Ideas2IT speaker in the first 3 min high
  4. series       another call in the same calendar series is in a project   high
     calendar     attendee email or domain listed in a project's setup        high
  5. learned_rule rules from earlier PM answers                    high 2+ / medium 1
  6. similar_call shares a client speaker with the project's calls (8 weeks)  medium
  7. none         Other

Without a transcript (a call only listed, not captured) the transcript signals do not
fire; calendar, title, rules and tags still do.

Series mates count only when they were grouped with high confidence by a signal other
than the series itself, so two calls can never hold each other in a project.

The series comes from the tag, else the series mates, else a series name in the title or said in the opener, else a learned
rule, else the project's weekly slot (same weekday, start within 30 minutes).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from csa.analysis.learning import (Rule, is_generic_title, norm_title, slot_minutes_apart,
                                   slot_of)
from csa.analysis.sides import norm_name
from csa.models import Meeting, Side
from csa.setup.project import Project, Series
from csa.setup.tags import Tag

TAG_WINDOW = timedelta(minutes=30)
SLOT_WINDOW_MINUTES = 30
OPENER_SECONDS = 180
OPENER_WORDS = 450          # about 3 minutes of speech, when there are no timestamps
SIMILAR_WINDOW = timedelta(weeks=8)
NOTE_TAG_RE = re.compile(r"(?<![\w#])#([A-Za-z][A-Za-z0-9]{1,9})\b")


@dataclass(frozen=True)
class SeriesMate:
    """Another recorded call of the same calendar series, and where it is grouped."""
    project_code: str
    series_id: str | None
    group_source: str | None
    group_confidence: str | None


@dataclass
class GroupResult:
    project_code: str | None
    series_id: str | None = None
    series_name: str | None = None
    source: str = "none"
    confidence: str | None = None
    guesses: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)   # ambiguous signals, for the report

    @property
    def is_other(self) -> bool:
        return self.project_code is None


def apply(meeting: Meeting, result: GroupResult, projects: dict[str, Project]) -> None:
    meeting.project_code = result.project_code
    meeting.client = projects[result.project_code].client if result.project_code else None
    meeting.series_id = result.series_id
    meeting.series_name = result.series_name
    meeting.group_source = result.source
    meeting.group_confidence = result.confidence
    meeting.group_guesses = list(result.guesses)


# ---------- helpers ----------

def _ts_seconds(ts: str | None) -> int | None:
    if not ts:
        return None
    parts = [int(p) for p in ts.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def opener_text(meeting: Meeting, side: Side | None) -> str:
    """Text said in the first 3 minutes (or first 450 words), optionally by one side."""
    out: list[str] = []
    words = 0
    for turn in meeting.turns:
        secs = _ts_seconds(turn.timestamp)
        if secs is not None and secs > OPENER_SECONDS:
            break
        if secs is None and words >= OPENER_WORDS:
            break
        words += len(turn.text.split())
        if side is None or turn.side is side:
            out.append(turn.text)
    return norm_name(" ".join(out))


def title_text(title: str) -> str:
    """Normalized title for phrase matching; '' for generic titles. Underscores split words."""
    return "" if is_generic_title(title) else norm_name(title.replace("_", " "))


def _says(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(norm_name(phrase))}(?!\w)", text) is not None


def _single(codes: set[str], signal: str, skipped: list[str]) -> str | None:
    if len(codes) == 1:
        return next(iter(codes))
    if len(codes) > 1:
        skipped.append(f"{signal}: matches {', '.join(sorted(codes))}")
    return None


def _outside_names(meeting: Meeting) -> set[str]:
    """Client or unknown people in the call, by normalized name."""
    names = {norm_name(t.speaker) for t in meeting.turns if t.side is not Side.IDEAS2IT}
    names |= {norm_name(p.name) for p in meeting.participants if p.side is not Side.IDEAS2IT}
    return names


def _slot_series(project: Project, start: datetime) -> Series | None:
    hits = []
    for s in project.series:
        gaps = [g for d in s.weekdays
                if (g := slot_minutes_apart(slot_of(start, s.tz), f"{d} {s.start_time}")) is not None]
        if gaps and min(gaps) <= SLOT_WINDOW_MINUTES:
            hits.append(s)
    return hits[0] if len(hits) == 1 else None


def series_for(project: Project, meeting: Meeting, rule_series: str | None = None) -> Series | None:
    """The project's recurring call this meeting belongs to: by name, rule, then time slot."""
    heard = opener_text(meeting, None) + " | " + title_text(meeting.title)
    spoken = [s for s in project.series if any(_says(heard, n) for n in s.spoken_names)]
    if len(spoken) == 1:
        return spoken[0]
    if rule_series and (s := project.series_by_id(rule_series)):
        return s
    return _slot_series(project, meeting.start_time)


def _rule_matches(rule: Rule, meeting: Meeting, outside: set[str], tz: str) -> bool:
    if rule.rule_type == "speaker":
        return rule.value in outside
    if rule.rule_type == "title":
        return not is_generic_title(meeting.title) and norm_title(meeting.title) == rule.value
    gap = slot_minutes_apart(slot_of(meeting.start_time, tz), rule.value)
    return gap is not None and gap <= SLOT_WINDOW_MINUTES


# ---------- grouping ----------

def group(meeting: Meeting, projects: list[Project], tags: list[Tag], rules: list[Rule],
          past: list[Meeting], tz: str, mates: list[SeriesMate] = ()) -> GroupResult:
    by_code = {p.project_code: p for p in projects}
    skipped: list[str] = []

    def done(code: str, source: str, confidence: str, series: Series | None = None,
             rule_series: str | None = None) -> GroupResult:
        s = series or series_for(by_code[code], meeting, rule_series)
        return GroupResult(code, s.series_id if s else None, s.name if s else None,
                           source, confidence, [], skipped)

    # 1. starting-now tag
    near = [t for t in tags if t.project_code in by_code
            and abs(t.started_at - meeting.start_time) <= TAG_WINDOW]
    if near:
        best = min(abs(t.started_at - meeting.start_time) for t in near)
        closest = [t for t in near if abs(t.started_at - meeting.start_time) == best]
        if (code := _single({t.project_code for t in closest}, "tag", skipped)):
            tag = closest[0]
            series = by_code[code].series_by_id(tag.series_id) if tag.series_id else None
            if tag.series_id is None:
                return GroupResult(code, None, None, "tag", "high", [], skipped)
            return done(code, "tag", "high", series)

    # 2. #CODE in the PM's notes
    codes = {m.upper() for m in NOTE_TAG_RE.findall(meeting.notes)} & set(by_code)
    if (code := _single(codes, "note_tag", skipped)):
        return done(code, "note_tag", "high")

    # 2b. project name in the call title
    title = title_text(meeting.title)
    codes = {p.project_code for p in projects if any(_says(title, n) for n in p.spoken_names)}
    if (code := _single(codes, "title", skipped)):
        return done(code, "title", "high")

    # 3. project name said by an Ideas2IT speaker in the opener
    opener = opener_text(meeting, Side.IDEAS2IT)
    codes = {p.project_code for p in projects if any(_says(opener, n) for n in p.spoken_names)}
    if (code := _single(codes, "spoken_name", skipped)):
        return done(code, "spoken_name", "high")

    # 4. calendar series: other calls of the same recurring event
    sure = [m for m in mates if m.project_code in by_code and m.group_confidence == "high"
            and m.group_source != "series"]
    if (code := _single({m.project_code for m in sure}, "series", skipped)):
        ids = {m.series_id for m in sure if m.project_code == code and m.series_id}
        series = by_code[code].series_by_id(ids.pop()) if len(ids) == 1 else None
        return done(code, "series", "high", series)

    # 4b. calendar attendees: emails or domains from setup
    emails = {e.lower() for p in meeting.participants for e in p.emails}
    domains = {e.rsplit("@", 1)[1] for e in emails if "@" in e}
    codes = set()
    for p in projects:
        client_emails = {c.email for c in p.client_team if c.email}
        if emails & client_emails or domains & set(p.client_domains):
            codes.add(p.project_code)
    if (code := _single(codes, "calendar", skipped)):
        return done(code, "calendar", "high")

    # 5. learned rules
    outside = _outside_names(meeting)
    hits = [r for r in rules if r.project_code in by_code and _rule_matches(r, meeting, outside, tz)]
    per_project = Counter(r.project_code for r in hits)
    if per_project:
        top = max(per_project.values())
        if (code := _single({c for c, n in per_project.items() if n == top}, "learned_rule", skipped)):
            series_votes = Counter(r.series_id for r in hits if r.project_code == code and r.series_id)
            rule_series = series_votes.most_common(1)[0][0] if series_votes else None
            return done(code, "learned_rule", "high" if top >= 2 else "medium",
                        rule_series=rule_series)

    # 6. similar past calls: shared client speakers in the last 8 weeks
    shared: Counter[str] = Counter()
    for m in past:
        if (m.project_code in by_code and m.meeting_id != meeting.meeting_id
                and timedelta(0) <= meeting.start_time - m.start_time <= SIMILAR_WINDOW):
            n = len(outside & {norm_name(t.speaker) for t in m.turns if t.side is Side.CLIENT})
            if n:
                shared[m.project_code] = max(shared[m.project_code], n)
    if shared:
        top = max(shared.values())
        if (code := _single({c for c, n in shared.items() if n == top}, "similar_call", skipped)):
            return done(code, "similar_call", "medium")

    # 7. Other, with up to two guesses from the weaker evidence above
    score: Counter[str] = Counter(per_project) + shared
    for p in projects:
        if _slot_series(p, meeting.start_time):
            score[p.project_code] += 1
    guesses = [c for c, _ in sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))[:2]]
    return GroupResult(None, None, None, "none", None, guesses, skipped)
