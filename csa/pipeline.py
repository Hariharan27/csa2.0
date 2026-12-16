"""Capture and assignment flows: tie sources, setup, sides, grouping and stores together.

The CLI calls these; each returns what it did so the caller can report it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from csa.analysis import grouping
from csa.analysis.grouping import GroupResult
from csa.analysis.learning import RuleStore, rules_from_assignment
from csa.analysis.sides import SideHints, resolve_sides
from csa.config import Settings
from csa.errors import CSAError
from csa.models import Meeting, Side
from csa.setup.project import Project, ProjectStore
from csa.setup.tags import TagStore
from csa.sources import wispr
from csa.store import MeetingStore, SaveResult


@dataclass
class CaptureOutcome:
    meeting: Meeting
    saved: SaveResult
    group: GroupResult | None    # None when the PM's earlier assignment was kept


@dataclass
class AssignOutcome:
    meeting: Meeting
    new_rules: int


def email_sides(projects: list[Project]) -> dict[str, Side]:
    """People emails across all projects. Validation keeps them consistent."""
    out: dict[str, Side] = {}
    for p in projects:
        out.update(p.email_sides())
    return out


def _hints(projects: list[Project], project: Project | None) -> SideHints:
    return SideHints(email_sides(projects), project.name_sides() if project else {})


def capture(raw: dict[str, Any], settings: Settings, root: Path,
            overrides: Mapping[str, Side], captured_by: str | None) -> CaptureOutcome:
    projects = ProjectStore(root, settings).load_all()
    by_code = {p.project_code: p for p in projects}
    meetings = MeetingStore(root)

    meeting = wispr.parse_meeting(raw, settings, hints=_hints(projects, None))
    previous = (meetings.load(meeting.source, meeting.meeting_id)
                if meetings.exists(meeting.source, meeting.meeting_id) else None)

    # The PM's earlier side choices stay unless overridden now.
    merged = dict(previous.side_overrides) if previous else {}
    merged.update({name: side.value for name, side in overrides.items()})
    meeting.side_overrides = merged
    meeting.captured_by = captured_by or (previous.captured_by if previous else None)

    result: GroupResult | None
    if previous and previous.group_source == "pm" and previous.project_code in by_code:
        # Never overwrite a call the PM sorted by hand.
        for key in ("project_code", "client", "series_id", "series_name", "group_source",
                    "group_confidence", "group_guesses"):
            setattr(meeting, key, getattr(previous, key))
        result = None
    else:
        resolve_sides(meeting, settings, _hints(projects, None))
        result = grouping.group(
            meeting, projects, TagStore(root).load_all(), RuleStore(root).load_all(),
            meetings.load_all(), settings.display_tz)
        grouping.apply(meeting, result, by_code)

    resolve_sides(meeting, settings, _hints(projects, by_code.get(meeting.project_code or "")))
    return CaptureOutcome(meeting, meetings.save(meeting), result)


def assign(source: str, meeting_id: str, project_code: str, series_id: str | None,
           by: str | None, settings: Settings, root: Path,
           overrides: Mapping[str, Side] | None = None) -> AssignOutcome:
    """The PM puts a call in a project (sorting Other, or correcting a guess).

    overrides: the PM's side choices for speakers in this call; client speakers become
    speaker rules, so the next call with them groups itself.
    """
    store = ProjectStore(root, settings)
    project = store.load(project_code)
    projects = store.load_all()
    if series_id and project.series_by_id(series_id) is None:
        known = ", ".join(s.series_id for s in project.series) or "none set up"
        raise CSAError(f"Project {project.project_code} has no series {series_id!r}. Known: {known}.")

    meetings = MeetingStore(root)
    meeting = meetings.load(source, meeting_id)
    known = {t.speaker for t in meeting.turns} | {p.name for p in meeting.participants}
    missing = sorted(set(overrides or {}) - known)
    if missing:
        raise CSAError(f"Not in this call: {', '.join(missing)}. "
                       f"People in it: {', '.join(sorted(known)) or 'none'}.")
    meeting.side_overrides.update({n: s.value for n, s in (overrides or {}).items()})
    series = project.series_by_id(series_id) if series_id else None
    grouping.apply(meeting, GroupResult(project.project_code, series.series_id if series else None,
                                        series.name if series else None, "pm", "high"),
                   {project.project_code: project})
    resolve_sides(meeting, settings, _hints(projects, project))
    meetings.save(meeting)

    new_rules = RuleStore(root).add(rules_from_assignment(
        meeting, project.project_code, meeting.series_id, by, settings.display_tz))
    return AssignOutcome(meeting, new_rules)
