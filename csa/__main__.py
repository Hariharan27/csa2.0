"""Command line entry point: python3 -m csa <command>.

Commands
    capture RAW_FILE   validate a raw Wispr capture, save it, print a report.

Exit codes: 0 ok, 2 bad input or source data, 1 unexpected error.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from csa.config import load_settings
from csa.errors import CSAError
from csa.models import Meeting, Side, TranscriptStatus
from csa.sources import wispr
from csa.sources import wispr_fields
from csa.store import MeetingStore

log = logging.getLogger("csa")


def _report(meeting: Meeting, tz: ZoneInfo, saved: str, show_transcript: bool) -> str:
    start = meeting.start_time.astimezone(tz)
    end = meeting.end_time.astimezone(tz).strftime("%H:%M") if meeting.end_time else "?"
    lines = [
        f"Meeting:     {meeting.title}",
        f"When:        {start:%a %d %b %Y, %H:%M}-{end} ({tz.key})",
        f"Meeting id:  {meeting.meeting_id}",
        f"Transcript:  {meeting.transcript_status.value}",
        f"Saved:       {saved}",
    ]
    if meeting.shared:
        lines.append(f"Shared by:   {meeting.owner_name or 'someone else'} (their notes, not yours)")
    if meeting.share_link:
        lines.append(f"Link:        {meeting.share_link}")

    if meeting.transcript_status is TranscriptStatus.PROCESSING:
        lines.append("\nWispr is still processing this meeting. Run capture again later.")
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
    meeting = wispr.parse_meeting(raw, settings, overrides)
    if args.captured_by:
        meeting.captured_by = args.captured_by

    store = MeetingStore(Path(args.data_dir) if args.data_dir else settings.data_dir)
    result = store.save(meeting)
    saved = f"{result.value} -> {store.path_for(meeting)}"
    log.info("capture meeting_id=%s status=%s result=%s", meeting.meeting_id,
             meeting.transcript_status.value, result.value)

    if not wispr_fields.VERIFIED:
        print("Note: Wispr field names not yet verified against a real response "
              "(csa/sources/wispr_fields.py).", file=sys.stderr)
    print(_report(meeting, ZoneInfo(settings.display_tz), saved, args.show_transcript))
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
    cap.add_argument("--data-dir", help="where to save (default: CSA_DATA_DIR or ./data)")
    cap.add_argument("--captured-by", help="email of the person running capture")
    cap.set_defaults(func=cmd_capture)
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
