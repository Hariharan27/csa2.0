"""Command line entry point: python3 -m csa <command>.

Commands
    capture RAW_FILE                  validate a raw Wispr capture, group it, save, report.
    transcript MEETING_ID             print a saved meeting's turns with each side.
    rate MEETING_ID FINDINGS_FILE     check findings, rate the call, save, report.
    outcome MEETING_ID FINDINGS_FILE  internal call: check its outcomes, save, report.
    project save|show|list|check|draft  project setup; draft one from a call in Other.
    tag CODE [--series ID]            "starting now": the next call belongs to CODE.
    calls FILE                        map listed calls (and upcoming ones) to projects.
    other                             list calls that matched no project, with guesses.
    regroup                           map all calls again after a setup change.
    assign MEETING_ID CODE            put a call in a project; learn rules from it.
    profile confirm-wispr|set|show    Wispr settings done (FR-SET-06); first-run answers.
    status                            what is set up and what needs attention.
    pending [--days N] [--all]        calls to analyse now (JSON for the skill).
    report [--days N]                 write the project-wise HTML sentiment report.

Exit codes: 0 ok, 2 bad input or source data, 1 unexpected error.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from csa import pipeline
from csa.analysis import sentiment
from csa.analysis.outcome import analyse_outcome
from csa.analysis.grouping import GroupResult
from csa.calls import CallEntry
from csa.config import load_settings
from csa.errors import CSAError
from csa.models import Meeting, Outcome, OutcomeKind, Rating, Side, TranscriptStatus
from csa.setup import readiness
from csa.setup.draft import draft_from_call
from csa.setup.project import ProjectStore, validate_project
from csa.setup.tags import ProfileStore, TagStore, make_tag
from csa.sources import wispr
from csa.sources import wispr_fields
from csa.store import MeetingStore, OutcomeStore, RatingStore, SaveResult, record_filename

log = logging.getLogger("csa")


def _group_line(meeting: Meeting, result: GroupResult | None) -> list[str]:
    if meeting.project_code:
        series = f" / {meeting.series_name}" if meeting.series_name else ""
        how = "sorted by the PM, kept" if result is None else \
            f"by {meeting.group_source}, {meeting.group_confidence} confidence"
        lines = [f"Project:     {meeting.project_code}{series} ({how})"]
    else:
        guesses = ", ".join(meeting.group_guesses) or "none"
        lines = [f"Project:     Other (no match; guesses: {guesses})",
                 "             Sort it with: python3 -m csa assign <meeting_id> <CODE>"]
    if result and result.skipped:
        lines.append("Ambiguous:   " + "; ".join(result.skipped))
    return lines


def _report(meeting: Meeting, tz: ZoneInfo, saved: str, show_transcript: bool,
            group_lines: list[str] = ()) -> str:
    start = meeting.start_time.astimezone(tz)
    end = meeting.end_time.astimezone(tz).strftime("%H:%M") if meeting.end_time else "?"
    lines = [
        f"Meeting:     {meeting.title}",
        f"When:        {start:%a %d %b %Y, %H:%M}-{end} ({tz.key})",
        f"Meeting id:  {meeting.meeting_id}",
        f"Transcript:  {meeting.transcript_status.value}",
        f"Saved:       {saved}",
        *group_lines,
    ]
    if meeting.shared:
        lines.append(f"Shared by:   {meeting.owner_name or 'someone else'} (their notes, not yours)")
    if meeting.share_link:
        lines.append(f"Link:        {meeting.share_link}")

    if meeting.transcript_status is TranscriptStatus.PROCESSING:
        lines.append("\nWispr is still processing this meeting. It is marked to capture "
                     "again: the next call listing shows it when it is ready.")
    elif meeting.transcript_status is TranscriptStatus.NONE:
        lines.append("\nNo transcript for this meeting (probably not recorded).")

    if meeting.turns:
        counts: dict[str, list] = {}
        for turn in meeting.turns:
            entry = counts.setdefault(turn.speaker, [turn.side, 0, 0])
            entry[1] += 1
            entry[2] += len(turn.text.split())
        lines.append("\nSpeakers:")
        for name, (side, n_turns, words) in counts.items():
            lines.append(f"  - {name:<28} {side.value:<9} {n_turns:>3} turns, {words:>5} words")
        client_words = sum(len(t.text.split()) for t in meeting.client_turns())
        lines.append(f"Client words: {client_words}")
    elif meeting.transcript_text:
        lines.append("\nTranscript has no 'Speaker: text' lines; speakers could not be split.")

    if meeting.unknown_speakers:
        lines.append(
            "\nUnknown side for: " + ", ".join(meeting.unknown_speakers)
            + "\nRe-run with --client NAME or --internal NAME to set them."
        )

    if show_transcript and meeting.turns:
        lines.append("\nTranscript:")
        for turn in meeting.turns:
            stamp = f"[{turn.timestamp}] " if turn.timestamp else ""
            lines.append(f"{stamp}{turn.speaker} ({turn.side.value}): {turn.text}")
    elif show_transcript and meeting.transcript_text:
        lines.append("\nTranscript:\n" + meeting.transcript_text)
    return "\n".join(lines)


def cmd_capture(args: argparse.Namespace) -> int:
    settings = load_settings()
    overrides = {name: Side.CLIENT for name in args.client}
    overrides.update({name: Side.IDEAS2IT for name in args.internal})

    raw = wispr.load_raw(Path(args.raw_file))
    out = pipeline.capture(raw, settings, _data_dir(args), overrides, args.captured_by)
    meeting = out.meeting
    log.info("capture meeting_id=%s status=%s result=%s project=%s", meeting.meeting_id,
             meeting.transcript_status.value, out.saved.value, meeting.project_code or "other")

    if not wispr_fields.VERIFIED:
        print("Note: Wispr field names not yet verified against a real response "
              "(csa/sources/wispr_fields.py).", file=sys.stderr)
    saved = f"{out.saved.value} -> {MeetingStore(_data_dir(args)).path_for(meeting)}"
    print(_report(meeting, ZoneInfo(settings.display_tz), saved, args.show_transcript,
                  _group_line(meeting, out.group)))
    return 0


def _data_dir(args: argparse.Namespace) -> Path:
    return Path(args.data_dir) if args.data_dir else load_settings().data_dir


def cmd_transcript(args: argparse.Namespace) -> int:
    meeting = MeetingStore(_data_dir(args)).load(args.source, args.meeting_id)
    tz = ZoneInfo(load_settings().display_tz)
    print(f"{meeting.title} | {meeting.start_time.astimezone(tz):%d %b %Y %H:%M} | "
          f"status {meeting.transcript_status.value}")
    if meeting.unknown_speakers:
        print("Unknown side: " + ", ".join(meeting.unknown_speakers))
    for turn in meeting.turns:
        if args.client_only and turn.side is not Side.CLIENT:
            continue
        stamp = f"[{turn.timestamp}] " if turn.timestamp else ""
        print(f"{stamp}{turn.speaker} ({turn.side.value}): {turn.text}")
    return 0


def _rating_report(rating: Rating, saved: str) -> str:
    lines = [
        f"Rating:      {rating.level.label}",
        f"Confidence:  {rating.confidence.value}",
        f"Coverage:    {rating.coverage}",
        f"Saved:       {saved}",
    ]
    if rating.reasons:
        lines.append("\nReasons:")
        for r in rating.reasons:
            at = f", {r.timestamp}" if r.timestamp else ""
            lines.append(f"  [{r.weight}] {r.sign}: {r.note}")
            lines.append(f"      \"{r.quote}\" ({r.speaker}, {r.date}{at})")
    else:
        lines.append("\nNo warning signs found in the client's words.")
    if rating.actions:
        lines.append("\nActions for the PM:")
        lines.extend(f"  {i}. {a}" for i, a in enumerate(rating.actions, start=1))
    return "\n".join(lines)


def cmd_rate(args: argparse.Namespace) -> int:
    root = _data_dir(args)
    meeting = MeetingStore(root).load(args.source, args.meeting_id)
    findings = sentiment.load_findings(Path(args.findings_file))
    rating = sentiment.rate_meeting(meeting, findings, rated_by=args.rated_by)
    store = RatingStore(root)
    result = store.save(rating)
    log.info("rate meeting_id=%s level=%s result=%s", rating.meeting_id,
             rating.level.value, result.value)
    print(_rating_report(rating, f"{result.value} -> {store.path_for(rating)}"))
    return 0


def _outcome_report(outcome: Outcome, saved: str) -> str:
    lines = [f"Outcome:     {outcome.summary}", f"Saved:       {saved}"]
    for kind in OutcomeKind:
        items = outcome.of(kind)
        if not items:
            continue
        lines.append(f"\n{kind.label}s ({len(items)})")
        for item in items:
            extra = ", ".join(x for x in (item.owner, f"due {item.due}" if item.due else None) if x)
            lines.append(f"  - {item.text}" + (f" [{extra}]" if extra else ""))
            lines.append(f'    "{item.quote}" - {item.speaker}')
    if not outcome.items:
        lines.append("\nNo decisions, blockers, open questions, actions or client risks found.")
    return "\n".join(lines)


def cmd_outcome(args: argparse.Namespace) -> int:
    root = _data_dir(args)
    meeting = MeetingStore(root).load(args.source, args.meeting_id)
    findings = sentiment.load_findings(Path(args.findings_file))
    outcome = analyse_outcome(meeting, findings, analysed_by=args.by)
    store = OutcomeStore(root)
    result = store.save(outcome)
    log.info("outcome meeting_id=%s items=%d result=%s", outcome.meeting_id,
             len(outcome.items), result.value)
    print(_outcome_report(outcome, f"{result.value} -> {store.path_for(outcome)}"))
    return 0


# ---------- setup ----------

def cmd_project_save(args: argparse.Namespace) -> int:
    settings = load_settings()
    store = ProjectStore(_data_dir(args), settings)
    try:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CSAError(f"Project file not found: {args.file}") from exc
    except json.JSONDecodeError as exc:
        raise CSAError(f"Project file is not valid JSON: {args.file} ({exc.msg})") from exc
    project, problems, warnings = validate_project(data, settings, store.load_all())
    for w in warnings:
        print(f"Warning: {w}", file=sys.stderr)
    if project is None:
        raise CSAError("Project setup needs fixing:\n- " + "\n- ".join(problems))
    result = store.save(project)
    print(f"Project {project.project_code} ({project.name}, {project.client}): {result.value}")
    print(f"  Ideas2IT team: {len(project.ideas2it_team)}, client team: {len(project.client_team)}, "
          f"series: {len(project.series)}, capture: {project.capture.value}")
    if not project.setup_checked_on:
        print("  Not yet checked by the delivery manager "
              f"(csa project check {project.project_code} --by EMAIL).")
    if result is not SaveResult.UNCHANGED:
        moves = pipeline.regroup(settings, _data_dir(args))
        _print_moves(moves)
    return 0


def cmd_project_show(args: argparse.Namespace) -> int:
    project = ProjectStore(_data_dir(args), load_settings()).load(args.code)
    print(json.dumps(project.to_dict(), indent=2, ensure_ascii=False))
    return 0


def cmd_project_list(args: argparse.Namespace) -> int:
    projects = ProjectStore(_data_dir(args), load_settings()).load_all()
    if not projects:
        print("No projects set up yet.")
    for p in projects:
        checked = f"checked {p.setup_checked_on}" if p.setup_checked_on else "NOT checked"
        series = ", ".join(f"{s.series_id} ({s.days_text} {s.start_time})" for s in p.series) or "no series"
        print(f"{p.project_code:<10} {p.name} | {p.client} | {checked} | {series}")
    return 0


def cmd_project_check(args: argparse.Namespace) -> int:
    project = ProjectStore(_data_dir(args), load_settings()).mark_checked(args.code, args.by)
    print(f"Project {project.project_code} setup checked by {project.setup_checked_by} "
          f"on {project.setup_checked_on}.")
    return 0


def cmd_tag(args: argparse.Namespace) -> int:
    settings = load_settings()
    root = _data_dir(args)
    project = ProjectStore(root, settings).load(args.code)
    if args.at:
        at = datetime.fromisoformat(args.at.replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=ZoneInfo(settings.display_tz))
    else:
        at = datetime.now(timezone.utc)
    tag = make_tag(project, args.series, at, args.by)
    result = TagStore(root).save(tag)
    local = tag.started_at.astimezone(ZoneInfo(settings.display_tz))
    what = tag.series_name or "one-off call"
    print(f"Tagged: {project.project_code} / {what} at {local:%a %d %b %H:%M} ({result.value}).")
    print("A Wispr call starting within 30 minutes of this time will be grouped here.")
    print("This does not start recording: press record in Wispr if it has not started.")
    return 0


def _when(dt: datetime, tz: ZoneInfo) -> str:
    return f"{dt.astimezone(tz):%a %d %b %H:%M}"


def _people(entry: CallEntry) -> str:
    names = [a.name + (f" ({a.email})" if a.email else "") for a in entry.attendees[:4]]
    more = len(entry.attendees) - 4
    return ", ".join(names) + (f" +{more}" if more > 0 else "") if names else "no attendees listed"


def _mapped(entry: CallEntry) -> str:
    if entry.is_other:
        return "Other"
    series = f" / {entry.series_name}" if entry.series_name else ""
    how = "you" if entry.group_source == "pm" else entry.group_source
    return f"{entry.project_code}{series} ({how})"


def _print_other(others: list[CallEntry], tz: ZoneInfo) -> None:
    for i, e in enumerate(others, start=1):
        guess = ", ".join(e.group_guesses) or "none"
        print(f"  {i}. {_when(e.start_time, tz)}  {e.title}  [id {e.meeting_id}]")
        print(f"     people: {_people(e)} | guess: {guess}")


def _print_moves(moves: list[pipeline.Move]) -> None:
    for m in moves:
        print(f"Moved: {m.entry.title} ({m.entry.meeting_id}) "
              f"{m.old_code or 'Other'} -> {m.new_code or 'Other'}")


def cmd_calls(args: argparse.Namespace) -> int:
    settings = load_settings()
    tz = ZoneInfo(settings.display_tz)
    try:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CSAError(f"Calls file not found: {args.file}") from exc
    except json.JSONDecodeError as exc:
        raise CSAError(f"Calls file is not valid JSON: {args.file} ({exc.msg})") from exc
    items, events = pipeline.load_calls_file(data)
    view = pipeline.list_calls(items, events, settings, _data_dir(args))
    log.info("calls listed=%d other=%d upcoming=%d", len(view.listed), len(view.other),
             len(view.upcoming))

    if view.ready:
        print("Ready to capture now (Wispr was still processing them before)")
        for e in view.ready:
            print(f"  {_when(e.start_time, tz)}  {e.title}  [id {e.meeting_id}]")
        print()
    if view.waiting:
        names = ", ".join(e.title for e in view.waiting)
        print(f"Still processing in Wispr, will be offered again: {names}\n")
    print("Your calls" if view.listed else "No recorded calls in this period.")
    for e in view.listed:
        status = "" if e.has_transcript else "  (no transcript yet)"
        print(f"  {_when(e.start_time, tz)}  {e.title:<34} -> {_mapped(e)}{status}")
    if view.other:
        print(f"\nOther: {len(view.other)} call(s) need a project")
        _print_other(view.other, tz)
    if view.upcoming:
        print("\nComing up")
        for u in view.upcoming:
            where = (f"{u.project_code}" + (f" / {u.series_name}" if u.series_name else "")
                     if u.project_code else "no project yet")
            print(f"  {_when(u.start_time, tz)}  {u.title:<34} -> {where}")
    if view.other:
        print("\nNext: sort the Other calls - put each in a project, or set up a new project from it.")
    elif view.listed:
        print("\nNext: all calls are mapped. Analyse one?")
    return 0


def cmd_other(args: argparse.Namespace) -> int:
    settings = load_settings()
    others = pipeline.other_calls(settings, _data_dir(args))
    if not others:
        print("No calls in Other.")
        return 0
    print(f"Other: {len(others)} call(s) need a project")
    _print_other(others, ZoneInfo(settings.display_tz))
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    settings = load_settings()
    codes = {c.upper() for c in args.project} or None
    view = pipeline.pending_analysis(settings, _data_dir(args), args.days, codes=codes)
    tz = ZoneInfo(settings.display_tz)

    def row(p: pipeline.Pending) -> dict:
        e = p.entry
        return {"meeting_id": e.meeting_id, "source": e.source, "title": e.title,
                "start": _when(e.start_time, tz), "project_code": e.project_code,
                "kind": p.kind, "captured": e.captured}

    analyse = view.to_analyse + (view.auto_off if args.all else [])
    print(json.dumps({"analyse": [row(p) for p in analyse],
                      "auto_off": [] if args.all else [row(p) for p in view.auto_off],
                      "other": view.other, "processing": view.processing},
                     indent=2, ensure_ascii=False))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from csa.output.report import build_report, write_report
    settings = load_settings()
    days = args.days or settings.report_days
    data = build_report(settings, _data_dir(args), days)
    out_dir = Path(args.out) if args.out else settings.reports_dir
    today = datetime.now(ZoneInfo(settings.display_tz)).date().isoformat()
    path = write_report(data, out_dir, today)
    print(f"Report:  {path}")
    print(f"Summary: {data.summary()}")
    waiting = sum(1 for p in data.projects for c in p.calls if c.status == "waiting") + \
        sum(1 for c in data.internal if c.status == "waiting")
    off = sum(1 for p in data.projects for c in p.calls if c.status == "not_analysed")
    if waiting:
        print(f"Waiting: {waiting} call(s) not analysed yet (run pending, then rate/outcome).")
    if off:
        print(f"Auto-analyse off: {off} call(s) not analysed.")
    return 0


def cmd_regroup(args: argparse.Namespace) -> int:
    moves = pipeline.regroup(load_settings(), _data_dir(args))
    _print_moves(moves)
    print(f"{len(moves)} call(s) changed project." if moves else "No calls changed project.")
    return 0


def cmd_project_draft(args: argparse.Namespace) -> int:
    settings = load_settings()
    meeting = pipeline.find_call(args.source, args.meeting_id, settings, _data_dir(args))
    profile = ProfileStore(_data_dir(args)).load()
    draft, missing, unsure = draft_from_call(meeting, settings, args.pm or (
        profile.email if profile else None), args.recurring)
    out = (Path(args.out) if args.out else
           settings.runs_dir / "setup" / f"draft-{record_filename(args.source, args.meeting_id)}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Draft from call: {meeting.title} ({_when(meeting.start_time, ZoneInfo(settings.display_tz))})")
    print(f"  client domains: {', '.join(draft['client_domains']) or 'none found'}")
    print(f"  client people:  {', '.join(p['name'] for p in draft['client_team']) or 'none found'}")
    print(f"  our people:     {', '.join(p['name'] for p in draft['ideas2it_team']) or 'none found'}")
    if draft["series"]:
        s = draft["series"][0]
        print(f"  recurring:      {s['name']}, {', '.join(s['weekdays'])} {s['start_time']}")
    if unsure:
        print(f"  not sure which side: {', '.join(unsure)}")
    print(f"Still needed: {', '.join(missing) or 'nothing'}")
    print(f"Saved draft: {out}")
    return 0


def cmd_assign(args: argparse.Namespace) -> int:
    overrides = {name: Side.CLIENT for name in args.client}
    overrides.update({name: Side.IDEAS2IT for name in args.internal})
    out = pipeline.assign(args.source, args.meeting_id, args.code, args.series, args.by,
                          load_settings(), _data_dir(args), overrides)
    m = out.meeting
    series = f" / {m.series_name}" if m.series_name else ""
    print(f"Call {m.meeting_id} ({m.title}) is now in {m.project_code}{series}.")
    print(f"Learned {out.new_rules} new rule(s) for grouping calls like this.")
    _print_moves(out.moves)
    if m.unknown_speakers:
        print("Unknown side for: " + ", ".join(m.unknown_speakers))
    return 0


def cmd_profile_confirm(args: argparse.Namespace) -> int:
    profile = ProfileStore(_data_dir(args)).confirm_wispr(args.email)
    print(f"Wispr settings confirmed by {profile.email} on {profile.wispr_settings_confirmed_on}.")
    return 0


def _yes_no(value: str | None) -> bool | None:
    return None if value is None else value == "yes"


def cmd_profile_set(args: argparse.Namespace) -> int:
    profile = ProfileStore(_data_dir(args)).update(
        email=args.email, auto_analyse=_yes_no(args.auto_analyse),
        calendar_connected=_yes_no(args.calendar), setup_done=args.done)
    _print_profile(profile)
    return 0


def _print_profile(profile) -> None:
    calendar = {True: "connected", False: "not connected", None: "not asked"}
    print(f"Email:          {profile.email or 'not set'}")
    print(f"Auto-analyse:   {'on' if profile.auto_analyse else 'off'}")
    print(f"Calendar:       {calendar[profile.calendar_connected]}")
    print(f"Wispr settings: confirmed {profile.wispr_settings_confirmed_on}"
          if profile.wispr_settings_confirmed_on else "Wispr settings: not confirmed")
    print(f"First-run setup: done {profile.setup_done_on}" if profile.setup_done_on
          else "First-run setup: not done")


def cmd_profile_show(args: argparse.Namespace) -> int:
    profile = ProfileStore(_data_dir(args)).load()
    if profile is None:
        print("No profile yet. First-run setup has not been done.")
    else:
        _print_profile(profile)
    return 0


MARK = {"ok": "[ok]  ", "warn": "[warn]", "todo": "[todo]"}


def cmd_where(args: argparse.Namespace) -> int:
    settings = load_settings()
    print(f"data: {_data_dir(args)}")
    print(f"runs: {settings.runs_dir}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = _data_dir(args)
    settings = load_settings()
    tz = ZoneInfo(settings.display_tz)
    connector = readiness.load_connector_check(
        Path(args.connector) if args.connector else settings.runs_dir / "setup" / "connector-check.json")
    checks = readiness.run_checks(connector, ProfileStore(root).load(),
                                  ProjectStore(root, settings).load_all(),
                                  MeetingStore(root).load_all())
    print("CSA setup check")
    for c in checks:
        print(f"  {MARK[c.state.value]} {c.name:<20} {c.found}")
    fixes = ([c for c in checks if c.state is readiness.State.TODO]
             + [c for c in checks if c.state is readiness.State.WARN])
    if fixes:
        print("\nWhat to do next:")
        for i, c in enumerate(fixes, start=1):
            print(f"  {i}. {c.name}: {c.fix}")
    else:
        print("\nAll set. Calls will be captured and grouped.")
    upcoming = readiness.next_calls(connector)
    if upcoming:
        print("\nNext calls (tag any that have no client invite):")
        for title, start in upcoming:
            print(f"  - {start.astimezone(tz):%a %d %b %H:%M}  {title}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="csa", description="CSA 2.0 tools")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging to stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="validate, save and report one raw Wispr capture")
    cap.add_argument("raw_file", help="raw capture JSON written by the skill")
    cap.add_argument("--client", action="append", default=[], metavar="NAME",
                     help="treat this speaker as client (repeatable)")
    cap.add_argument("--internal", action="append", default=[], metavar="NAME",
                     help="treat this speaker as Ideas2IT (repeatable)")
    cap.add_argument("--show-transcript", action="store_true", help="print the full transcript")
    cap.add_argument("--data-dir", help="where to save (default: ~/.csa/data)")
    cap.add_argument("--captured-by", help="email of the person running capture")
    cap.set_defaults(func=cmd_capture)

    tr = sub.add_parser("transcript", help="print a saved meeting's turns with each side")
    tr.add_argument("meeting_id")
    tr.add_argument("--source", default="wispr")
    tr.add_argument("--client-only", action="store_true", help="print only client turns")
    tr.add_argument("--data-dir", help="where meetings are saved (default: ~/.csa/data)")
    tr.set_defaults(func=cmd_transcript)

    rate = sub.add_parser("rate", help="check findings, rate one call, save the rating")
    rate.add_argument("meeting_id")
    rate.add_argument("findings_file", help="findings JSON written by the skill")
    rate.add_argument("--source", default="wispr")
    rate.add_argument("--rated-by", help="email of the person running the rating")
    rate.add_argument("--data-dir", help="where meetings are saved (default: ~/.csa/data)")
    rate.set_defaults(func=cmd_rate)

    oc = sub.add_parser("outcome", help="internal call: check outcomes, save them")
    oc.add_argument("meeting_id")
    oc.add_argument("findings_file", help="outcome findings JSON written by the skill")
    oc.add_argument("--source", default="wispr")
    oc.add_argument("--by", help="email of the person running it")
    oc.add_argument("--data-dir", help="where meetings are saved (default: ~/.csa/data)")
    oc.set_defaults(func=cmd_outcome)

    def data_dir(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--data-dir", help="data folder (default: ~/.csa/data)")
        return p

    proj = sub.add_parser("project", help="one-time project setup").add_subparsers(
        dest="project_command", required=True)
    ps = data_dir(proj.add_parser("save", help="validate a project file and save it"))
    ps.add_argument("file")
    ps.set_defaults(func=cmd_project_save)
    pd = data_dir(proj.add_parser("draft", help="draft a new project from a call"))
    pd.add_argument("meeting_id")
    pd.add_argument("--source", default="wispr")
    pd.add_argument("--recurring", action="store_true", help="the call repeats weekly")
    pd.add_argument("--pm", help="PM email (default: your profile email)")
    pd.add_argument("--out", help="where to write the draft (default: <runs>/setup/)")
    pd.set_defaults(func=cmd_project_draft)
    pv = data_dir(proj.add_parser("show", help="print a project as JSON"))
    pv.add_argument("code")
    pv.set_defaults(func=cmd_project_show)
    data_dir(proj.add_parser("list", help="list projects")).set_defaults(func=cmd_project_list)
    pc = data_dir(proj.add_parser("check", help="delivery manager marks setup as checked"))
    pc.add_argument("code")
    pc.add_argument("--by", required=True, help="delivery manager's email")
    pc.set_defaults(func=cmd_project_check)

    tag = data_dir(sub.add_parser("tag", help='"starting now": tag the next call to a project'))
    tag.add_argument("code")
    tag.add_argument("--series", help="series id; omit for a one-off call")
    tag.add_argument("--at", help="start time, ISO (default now; local time if no zone)")
    tag.add_argument("--by", help="email of the PM")
    tag.set_defaults(func=cmd_tag)

    data_dir(sub.add_parser("other", help="calls that matched no project")).set_defaults(func=cmd_other)

    cl = data_dir(sub.add_parser("calls", help="map listed calls to projects and show them"))
    cl.add_argument("file", help="calls file written by the skill")
    cl.set_defaults(func=cmd_calls)

    data_dir(sub.add_parser("regroup", help="map all calls again")).set_defaults(func=cmd_regroup)

    asg = data_dir(sub.add_parser("assign", help="put a call in a project and learn from it"))
    asg.add_argument("meeting_id")
    asg.add_argument("code")
    asg.add_argument("--series", help="series id")
    asg.add_argument("--source", default="wispr")
    asg.add_argument("--by", help="email of the PM")
    asg.add_argument("--client", action="append", default=[], metavar="NAME",
                     help="this speaker is client (repeatable)")
    asg.add_argument("--internal", action="append", default=[], metavar="NAME",
                     help="this speaker is Ideas2IT (repeatable)")
    asg.set_defaults(func=cmd_assign)

    prof = sub.add_parser("profile", help="your CSA profile").add_subparsers(
        dest="profile_command", required=True)
    pcw = data_dir(prof.add_parser("confirm-wispr", help="record that Wispr settings are done"))
    pcw.add_argument("--email", required=True)
    pcw.set_defaults(func=cmd_profile_confirm)
    ps = data_dir(prof.add_parser("set", help="save first-run answers"))
    ps.add_argument("--email")
    ps.add_argument("--auto-analyse", choices=("yes", "no"))
    ps.add_argument("--calendar", choices=("yes", "no"), help="calendar connected in Wispr")
    ps.add_argument("--done", action="store_true", help="first-run setup is finished")
    ps.set_defaults(func=cmd_profile_set)
    data_dir(prof.add_parser("show", help="show your profile")).set_defaults(func=cmd_profile_show)

    pn = data_dir(sub.add_parser("pending", help="calls to analyse now, as JSON"))
    pn.add_argument("--days", type=int, default=7, help="look back this many days (default 7)")
    pn.add_argument("--all", action="store_true", help="include projects with auto-analyse off")
    pn.add_argument("--project", action="append", default=[], metavar="CODE",
                    help="only this project (repeatable)")
    pn.set_defaults(func=cmd_pending)

    rp = data_dir(sub.add_parser("report", help="write the HTML sentiment report"))
    rp.add_argument("--days", type=int, help="look back this many days (default 7)")
    rp.add_argument("--out", help="folder for the report (default: ~/.csa/reports)")
    rp.set_defaults(func=cmd_report)

    st = data_dir(sub.add_parser("status", help="setup check: what is ready, what to fix"))
    st.add_argument("--connector", help="Wispr check file (default: <runs>/setup/connector-check.json)")
    st.set_defaults(func=cmd_status)

    data_dir(sub.add_parser("where", help="show where CSA keeps its files")).set_defaults(func=cmd_where)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Logs carry ids and counts only, never transcript text (NFR-02).
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    try:
        return args.func(args)
    except CSAError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception:  # noqa: BLE001 - last-resort guard with a clear message
        log.exception("unexpected error")
        print("Error: unexpected failure; re-run with -v for details.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
