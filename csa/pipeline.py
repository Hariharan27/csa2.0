"""Flows that tie sources, setup, sides, grouping and stores together.

The CLI calls these; each returns what it did so the caller can report it.

Every call has an entry in the call index (csa.calls). A fully captured call also has a
meeting record; the two always carry the same grouping. A call the PM sorted by hand
(group_source "pm") is never re-mapped by anything here.

A capture asked for while Wispr is still processing is marked pending in the index; the
next call listing shows it as ready once Wispr has the transcript.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from csa.analysis import grouping
from csa.analysis.grouping import GroupResult, SeriesMate
from csa.analysis.learning import Rule, RuleStore, rules_from_assignment
from csa.analysis.sides import SideHints, call_kind, resolve_sides
from csa.calls import Attendee, CallEntry, CallIndex, copy_group
from csa.config import Settings
from csa.errors import CSAError
from csa.models import Meeting, Side, TranscriptStatus
from csa.setup.project import Project, ProjectStore
from csa.setup.tags import ProfileStore, Tag, TagStore, effective_auto_analyse
from csa.sources import wispr
from csa.store import MeetingStore, OutcomeStore, RatingStore, SaveResult


# ---------- shared context ----------

@dataclass
class Context:
    settings: Settings
    root: Path
    projects: list[Project]
    tags: list[Tag]
    rules: list[Rule]
    meetings: MeetingStore
    index: CallIndex
    past: list[Meeting] = field(default_factory=list)

    @property
    def by_code(self) -> dict[str, Project]:
        return {p.project_code: p for p in self.projects}

    def hints(self, project_code: str | None = None) -> SideHints:
        emails: dict[str, Side] = {}
        for p in self.projects:
            emails.update(p.email_sides())
        project = self.by_code.get(project_code or "")
        return SideHints(emails, project.name_sides() if project else {})


def load_context(settings: Settings, root: Path) -> Context:
    meetings = MeetingStore(root)
    return Context(settings, root, ProjectStore(root, settings).load_all(),
                   TagStore(root).load_all(), RuleStore(root).load_all(),
                   meetings, CallIndex(root), meetings.load_all())


def is_pm_sorted(record: Any, ctx: Context) -> bool:
    """The PM chose this call's project, and that project still exists."""
    return record.group_source == "pm" and record.project_code in ctx.by_code


def _mates(meeting: Meeting, ctx: Context) -> list[SeriesMate]:
    """Where the other calls of this call's calendar series are grouped now."""
    out = []
    for mate_id in meeting.series_meeting_ids:
        entry = ctx.index.get(meeting.source, mate_id)
        if entry is not None and entry.project_code:
            out.append(SeriesMate(entry.project_code, entry.series_id, entry.group_source,
                                  entry.group_confidence))
    return out


def _map(meeting: Meeting, ctx: Context) -> GroupResult | None:
    """Resolve sides and group, in place. None when the PM's choice was kept."""
    if is_pm_sorted(meeting, ctx):
        resolve_sides(meeting, ctx.settings, ctx.hints(meeting.project_code))
        return None
    resolve_sides(meeting, ctx.settings, ctx.hints())
    result = grouping.group(meeting, ctx.projects, ctx.tags, ctx.rules, ctx.past,
                            ctx.settings.display_tz, _mates(meeting, ctx))
    grouping.apply(meeting, result, ctx.by_code)
    resolve_sides(meeting, ctx.settings, ctx.hints(meeting.project_code))
    return result


def _all_entries(ctx: Context) -> list[CallEntry]:
    """The index, plus any captured meeting not indexed yet (captured before the index)."""
    entries = {(e.source, e.meeting_id): e for e in ctx.index.load_all()}
    for m in ctx.past:
        entries.setdefault((m.source, m.meeting_id), CallEntry.from_meeting(m))
    return sorted(entries.values(), key=lambda e: e.start_time, reverse=True)


def _meeting_for(entry: CallEntry, ctx: Context) -> Meeting:
    if entry.captured and ctx.meetings.exists(entry.source, entry.meeting_id):
        return ctx.meetings.load(entry.source, entry.meeting_id)
    return entry.to_meeting()


def _entry(source: str, meeting_id: str, ctx: Context) -> CallEntry:
    entry = ctx.index.get(source, meeting_id)
    if entry is not None:
        return entry
    if not ctx.meetings.exists(source, meeting_id):
        raise CSAError(f"No call {meeting_id!r} yet. List your calls or capture it first.")
    return CallEntry.from_meeting(ctx.meetings.load(source, meeting_id))


def _store(meeting: Meeting, entry: CallEntry, ctx: Context) -> None:
    copy_group(meeting, entry)
    entry.side_overrides = dict(meeting.side_overrides)
    if entry.captured:
        ctx.meetings.save(meeting)
    ctx.index.save(entry)


# ---------- capture (full call with transcript) ----------

@dataclass
class CaptureOutcome:
    meeting: Meeting
    saved: SaveResult
    group: GroupResult | None    # None when the PM's earlier choice was kept


def capture(raw: dict[str, Any], settings: Settings, root: Path,
            overrides: Mapping[str, Side], captured_by: str | None) -> CaptureOutcome:
    ctx = load_context(settings, root)
    meeting = wispr.parse_meeting(raw, settings, hints=ctx.hints())
    previous = (ctx.meetings.load(meeting.source, meeting.meeting_id)
                if ctx.meetings.exists(meeting.source, meeting.meeting_id) else None)
    earlier = previous or ctx.index.get(meeting.source, meeting.meeting_id)

    # The PM's earlier side choices stay unless overridden now.
    merged = dict(earlier.side_overrides) if earlier else {}
    merged.update({name: side.value for name, side in overrides.items()})
    meeting.side_overrides = merged
    meeting.captured_by = captured_by or (previous.captured_by if previous else None)
    if earlier is not None:
        copy_group(earlier, meeting)     # keeps a PM choice made from the call list

    result = _map(meeting, ctx)
    saved = ctx.meetings.save(meeting)
    entry = CallEntry.from_meeting(meeting)
    entry.capture_pending = meeting.transcript_status is TranscriptStatus.PROCESSING
    ctx.index.save(entry)
    return CaptureOutcome(meeting, saved, result)


# ---------- call list (no transcript) ----------

@dataclass
class Upcoming:
    title: str
    start_time: datetime
    project_code: str | None
    series_name: str | None


@dataclass
class CallsView:
    listed: list[CallEntry]          # calls from this listing, newest first
    other: list[CallEntry]           # every call still in Other, newest first
    upcoming: list[Upcoming]
    ready: list[CallEntry] = field(default_factory=list)     # was processing, capture now
    waiting: list[CallEntry] = field(default_factory=list)   # still processing in Wispr


def load_calls_file(data: Any) -> tuple[list[Any], list[Any]]:
    """Validate the calls file the skill writes. Returns (meetings, upcoming events).

    {"fetched_at": ISO, "meetings": [search_meetings results, all pages],
     "upcoming": <list_upcoming_meetings response> or null}
    """
    if not isinstance(data, dict):
        raise CSAError("Calls file must be a JSON object.")
    meetings = data.get("meetings")
    if not isinstance(meetings, list):
        raise CSAError('Calls file needs "meetings": the list of search_meetings results.')
    upcoming = data.get("upcoming") or {}
    events = upcoming.get("events") if isinstance(upcoming, dict) else None
    return meetings, events if isinstance(events, list) else []


def list_calls(items: list[Any], events: list[Any], settings: Settings, root: Path,
               now: datetime | None = None) -> CallsView:
    ctx = load_context(settings, root)
    now = now or datetime.now(timezone.utc)
    listed: list[CallEntry] = []
    for item in items:
        meeting_id, title, start, end, has_transcript, attendees = wispr.parse_listing(item)
        entry = ctx.index.get(wispr.SOURCE, meeting_id) or CallEntry(
            meeting_id, wispr.SOURCE, title, start, end, has_transcript)
        if not entry.captured:          # a captured call keeps its fuller record
            entry.title, entry.start_time, entry.end_time = title, start, end
            entry.has_transcript = has_transcript
            entry.attendees = [Attendee(n, e) for n, e in attendees]
        elif entry.capture_pending:     # only whether Wispr has finished matters here
            entry.has_transcript = has_transcript
        entry.listed_at = now
        meeting = _meeting_for(entry, ctx)
        _map(meeting, ctx)
        _store(meeting, entry, ctx)
        listed.append(entry)

    upcoming = []
    for event in events:
        parsed = wispr.parse_upcoming(event)
        if parsed is None or parsed[2] < now:
            continue
        event_id, title, start, end, attendees = parsed
        stub = CallEntry(event_id, "calendar", title, start, end, False,
                         [Attendee(n, e) for n, e in attendees]).to_meeting()
        _map(stub, ctx)
        upcoming.append(Upcoming(title, start, stub.project_code, stub.series_name))

    entries = _all_entries(ctx)
    other = [e for e in entries if e.is_other]
    pending = [e for e in entries if e.capture_pending]
    listed.sort(key=lambda e: e.start_time, reverse=True)
    upcoming.sort(key=lambda u: u.start_time)
    return CallsView(listed, other, upcoming,
                     [e for e in pending if e.has_transcript],
                     [e for e in pending if not e.has_transcript])


def other_calls(settings: Settings, root: Path) -> list[CallEntry]:
    return [e for e in _all_entries(load_context(settings, root)) if e.is_other]


def find_call(source: str, meeting_id: str, settings: Settings, root: Path) -> Meeting:
    """A call from the index or the meeting store, as a Meeting with sides resolved."""
    ctx = load_context(settings, root)
    meeting = _meeting_for(_entry(source, meeting_id, ctx), ctx)
    resolve_sides(meeting, settings, ctx.hints(meeting.project_code))
    return meeting


# ---------- regroup after setup changes ----------

@dataclass
class Move:
    entry: CallEntry
    old_code: str | None
    new_code: str | None


def regroup(settings: Settings, root: Path) -> list[Move]:
    """Map every call again (except PM-sorted ones); return the calls that changed project."""
    ctx = load_context(settings, root)
    moves: list[Move] = []
    for entry in _all_entries(ctx):
        if is_pm_sorted(entry, ctx):
            continue
        old = entry.project_code
        meeting = _meeting_for(entry, ctx)
        _map(meeting, ctx)
        _store(meeting, entry, ctx)
        if entry.project_code != old:
            moves.append(Move(entry, old, entry.project_code))
    return moves


# ---------- PM sorts a call ----------

@dataclass
class AssignOutcome:
    meeting: Meeting
    new_rules: int
    moves: list[Move]


def assign(source: str, meeting_id: str, project_code: str, series_id: str | None,
           by: str | None, settings: Settings, root: Path,
           overrides: Mapping[str, Side] | None = None) -> AssignOutcome:
    """The PM puts a call in a project: from the call list, Other, or to fix a guess.

    overrides: the PM's side choices for people in this call; client people become
    speaker rules, so the next call with them maps itself. Other calls that the new
    rules now match are moved too.
    """
    ctx = load_context(settings, root)
    project = ProjectStore(root, settings).load(project_code)
    if series_id and project.series_by_id(series_id) is None:
        known = ", ".join(s.series_id for s in project.series) or "none set up"
        raise CSAError(f"Project {project.project_code} has no series {series_id!r}. Known: {known}.")

    entry = _entry(source, meeting_id, ctx)
    meeting = _meeting_for(entry, ctx)

    known_people = {t.speaker for t in meeting.turns} | {p.name for p in meeting.participants}
    missing = sorted(set(overrides or {}) - known_people)
    if missing:
        raise CSAError(f"Not in this call: {', '.join(missing)}. "
                       f"People in it: {', '.join(sorted(known_people)) or 'none'}.")
    meeting.side_overrides.update({n: s.value for n, s in (overrides or {}).items()})

    series = (project.series_by_id(series_id) if series_id
              else grouping.series_for(project, meeting))
    grouping.apply(meeting, GroupResult(project.project_code, series.series_id if series else None,
                                        series.name if series else None, "pm", "high"),
                   {project.project_code: project})
    resolve_sides(meeting, settings, ctx.hints(project.project_code))
    _store(meeting, entry, ctx)

    new_rules = RuleStore(root).add(rules_from_assignment(
        meeting, project.project_code, meeting.series_id, by, settings.display_tz))
    # Always regroup: new rules, and calls of the same calendar series, may now match.
    return AssignOutcome(meeting, new_rules, regroup(settings, root))


# ---------- what needs analysing ----------

@dataclass
class Pending:
    entry: CallEntry
    kind: str            # client | internal | unknown (decided after capture)


@dataclass
class PendingView:
    to_analyse: list[Pending]      # auto-analyse on, transcript ready, not analysed yet
    auto_off: list[Pending]        # same, but the project or profile has auto-analyse off
    other: int                     # calls in the window with no project (sort them first)
    processing: int                # still processing in Wispr


def pending_analysis(settings: Settings, root: Path, days: int, now: datetime | None = None,
                     codes: set[str] | None = None) -> PendingView:
    """Calls of the last `days` days that have a project and a transcript but no rating
    or outcome yet. A call is done once it has either, so nothing is analysed twice."""
    ctx = load_context(settings, root)
    profile = ProfileStore(root).load()
    ratings, outcomes = RatingStore(root), OutcomeStore(root)
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    view = PendingView([], [], 0, 0)
    for entry in _all_entries(ctx):
        if entry.start_time < since:
            continue
        if entry.project_code not in ctx.by_code:
            view.other += entry.is_other
            continue
        if codes and entry.project_code not in codes:
            continue
        if entry.capture_pending and not entry.has_transcript:
            view.processing += 1
            continue
        if not entry.has_transcript or ratings.exists(entry.source, entry.meeting_id) \
                or outcomes.exists(entry.source, entry.meeting_id):
            continue
        meeting = _meeting_for(entry, ctx)
        resolve_sides(meeting, settings, ctx.hints(entry.project_code))
        item = Pending(entry, call_kind(meeting))
        on = effective_auto_analyse(ctx.by_code[entry.project_code], profile)
        (view.to_analyse if on else view.auto_off).append(item)
    return view


# ---------- calls for the report ----------

@dataclass
class ReportCall:
    entry: CallEntry
    meeting: Meeting       # full record if captured, else built from the listing
    kind: str              # client | internal | unknown


def report_calls(settings: Settings, root: Path, days: int,
                 now: datetime | None = None) -> tuple[list[ReportCall], dict[str, Project]]:
    """Every known call that started in the last `days` days, newest first, with sides
    resolved, plus the projects. The report layer turns these into views."""
    ctx = load_context(settings, root)
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    out = []
    for entry in _all_entries(ctx):
        if entry.start_time < since:
            continue
        meeting = _meeting_for(entry, ctx)
        resolve_sides(meeting, settings, ctx.hints(entry.project_code))
        out.append(ReportCall(entry, meeting, call_kind(meeting)))
    return out, ctx.by_code

