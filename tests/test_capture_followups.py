"""Calendar series grouping, retry of calls still processing, and the PM's capture choice."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from csa import pipeline
from csa.__main__ import main
from csa.analysis.grouping import SeriesMate, group
from csa.calls import CallIndex
from csa.config import Settings
from csa.errors import CSAError, RawInputError
from csa.models import TranscriptStatus
from csa.setup.project import Capture, ProjectStore, validate_project
from csa.sources import wispr

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))


def project_data(**changes):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    data.update(changes)
    return data


@pytest.fixture
def root(tmp_path):
    project, problems, _ = validate_project(project_data(capture="manual"), SETTINGS)
    assert not problems
    ProjectStore(tmp_path, SETTINGS).save(project)
    return tmp_path


def plain_raw(meeting_id="mtg_plain", start="2026-12-14T09:00:00Z", transcript=True,
              series=None, finalized=None):
    """A call with no title, spoken name or email that points at a project."""
    meeting = {"id": meeting_id, "title": "Sync", "start": start,
               "end": (datetime.fromisoformat(start.replace("Z", "+00:00"))
                       + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
               "has_transcript": transcript, "shared": False}
    if finalized is not None:
        meeting["finalized"] = finalized
    return {"meeting": meeting,
            "transcript": "Priya Nair: Hello all.\nDana Smith: Hi." if transcript else None,
            "participants": None, "series": series,
            "fetched_at": "2026-12-17T12:00:00Z"}


def series_response(*ids, recurring=True):
    return {"meeting_id": ids[0] if ids else "x", "recurring": recurring,
            "meetings": [{"id": i, "title": "Sync"} for i in ids], "has_more": False}


# ---------- Wispr source ----------

def test_series_ids_exclude_the_call_itself():
    m = wispr.parse_meeting(plain_raw(series=series_response("mtg_plain", "b", "a")), SETTINGS)
    assert m.series_meeting_ids == ["a", "b"]


def test_not_recurring_gives_no_series():
    raw = plain_raw(series={"recurring": False, "reason": "not_recurring", "meetings": []})
    assert wispr.parse_meeting(raw, SETTINGS).series_meeting_ids == []


def test_bad_series_is_rejected(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(json.dumps(plain_raw(series=["not", "an", "object"])))
    with pytest.raises(RawInputError, match="series"):
        wispr.load_raw(path)


def test_not_finalized_is_processing_even_after_grace():
    raw = plain_raw(transcript=False, finalized=False)
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)        # days after the call
    assert wispr.parse_meeting(raw, SETTINGS, now=now).transcript_status is TranscriptStatus.PROCESSING
    raw["meeting"]["finalized"] = True
    assert wispr.parse_meeting(raw, SETTINGS, now=now).transcript_status is TranscriptStatus.NONE


# ---------- grouping by calendar series ----------

def grouped(mates):
    project, _, _ = validate_project(project_data(), SETTINGS)
    meeting = wispr.parse_meeting(plain_raw(), SETTINGS)
    return group(meeting, [project], [], [], [], "Asia/Kolkata", mates)


def test_series_mate_groups_the_call_with_its_series():
    r = grouped([SeriesMate("SAMP", "weekly-status", "pm", "high")])
    assert (r.project_code, r.series_id, r.source, r.confidence) == (
        "SAMP", "weekly-status", "series", "high")


@pytest.mark.parametrize("mate", [
    SeriesMate("SAMP", None, "series", "high"),          # never from another series match
    SeriesMate("SAMP", None, "learned_rule", "medium"),  # never from a weak guess
    SeriesMate("GONE", None, "pm", "high"),              # project no longer set up
])
def test_weak_or_circular_mates_are_ignored(mate):
    assert grouped([mate]).is_other


# ---------- pipeline: series mates ----------

def test_call_joins_project_of_its_sorted_series_mate(root):
    pipeline.capture(plain_raw("mtg_a", "2026-12-07T09:00:00Z"), SETTINGS, root, {}, None)
    pipeline.assign("wispr", "mtg_a", "SAMP", "weekly-status", "priya@ideas2it.com", SETTINGS, root)
    out = pipeline.capture(plain_raw("mtg_b", series=series_response("mtg_a", "mtg_b")),
                           SETTINGS, root, {}, None)
    m = out.meeting
    assert (m.project_code, m.series_id, m.group_source) == ("SAMP", "weekly-status", "series")


def test_sorting_a_call_moves_its_series_mate(root):
    pipeline.capture(plain_raw("mtg_b", series=series_response("mtg_a", "mtg_b")),
                     SETTINGS, root, {}, None)
    assert CallIndex(root).get("wispr", "mtg_b").is_other
    pipeline.capture(plain_raw("mtg_a", "2026-12-07T09:00:00Z"), SETTINGS, root, {}, None)
    out = pipeline.assign("wispr", "mtg_a", "SAMP", None, None, SETTINGS, root)
    assert [(m.entry.meeting_id, m.new_code) for m in out.moves] == [("mtg_b", "SAMP")]


# ---------- pipeline: retry calls still processing ----------

def listing_item(meeting_id, has_transcript):
    return {"id": meeting_id, "title": "Sync", "start": "2026-12-14T09:00:00Z",
            "end": "2026-12-14T09:30:00Z", "has_transcript": has_transcript,
            "finalized": has_transcript, "attendees": ["Priya Nair"]}


def test_processing_call_is_offered_again_when_ready(root):
    out = pipeline.capture(plain_raw(transcript=False, finalized=False), SETTINGS, root, {}, None)
    assert out.meeting.transcript_status is TranscriptStatus.PROCESSING
    assert CallIndex(root).get("wispr", "mtg_plain").capture_pending

    view = pipeline.list_calls([listing_item("mtg_plain", False)], [], SETTINGS, root)
    assert ([e.meeting_id for e in view.waiting], view.ready) == (["mtg_plain"], [])
    view = pipeline.list_calls([listing_item("mtg_plain", True)], [], SETTINGS, root)
    assert ([e.meeting_id for e in view.ready], view.waiting) == (["mtg_plain"], [])

    out = pipeline.capture(plain_raw(), SETTINGS, root, {}, None)
    assert out.meeting.transcript_status is TranscriptStatus.READY
    assert not CallIndex(root).get("wispr", "mtg_plain").capture_pending
    view = pipeline.list_calls([listing_item("mtg_plain", True)], [], SETTINGS, root)
    assert (view.ready, view.waiting) == ([], [])


# ---------- pipeline: the PM's capture choice ----------

def in_project(root, raw=None):
    raw = raw or plain_raw()
    pipeline.capture(raw, SETTINGS, root, {}, None)
    pipeline.assign("wispr", raw["meeting"]["id"], "SAMP", None, None, SETTINGS, root)
    return pipeline.capture(raw, SETTINGS, root, {}, None)


def test_first_capture_asks_when_project_does_not_cover_the_call(root):
    assert in_project(root).ask_choice


def test_no_question_for_other_or_all_client_calls(root, tmp_path):
    assert not pipeline.capture(plain_raw(), SETTINGS, root, {}, None).ask_choice   # Other
    store = ProjectStore(root, SETTINGS)
    project = store.load("SAMP")
    project.capture = Capture.ALL_CLIENT_CALLS
    store.save(project)
    assert not in_project(root).ask_choice


def test_choose_series_adds_a_weekly_series_and_stops_asking(root):
    in_project(root)
    out = pipeline.choose("wispr", "mtg_plain", "series", "priya@ideas2it.com", SETTINGS, root)
    assert out.new_series
    series = ProjectStore(root, SETTINGS).load("SAMP").series_by_id("sync")
    assert (series.weekday, series.start_time, series.always_capture) == ("mon", "14:30", True)
    entry = CallIndex(root).get("wispr", "mtg_plain")
    assert (entry.series_id, entry.capture_choice, entry.capture_choice_by) == (
        "sync", "series", "priya@ideas2it.com")
    again = pipeline.capture(plain_raw(), SETTINGS, root, {}, None)
    assert not again.ask_choice
    assert CallIndex(root).get("wispr", "mtg_plain").capture_choice == "series"   # kept


def test_choose_series_twice_is_idempotent(root):
    in_project(root)
    pipeline.choose("wispr", "mtg_plain", "series", None, SETTINGS, root)
    second = pipeline.choose("wispr", "mtg_plain", "series", None, SETTINGS, root)
    assert not second.new_series
    assert [s.series_id for s in ProjectStore(root, SETTINGS).load("SAMP").series] == [
        "sprint-review", "weekly-status", "sync"]


def test_choose_client_covers_every_call(root):
    in_project(root)
    pipeline.choose("wispr", "mtg_plain", "client", None, SETTINGS, root)
    assert ProjectStore(root, SETTINGS).load("SAMP").capture is Capture.ALL_CLIENT_CALLS


def test_choose_once_asks_again_for_the_next_call(root):
    in_project(root)
    pipeline.choose("wispr", "mtg_plain", "once", None, SETTINGS, root)
    assert not pipeline.capture(plain_raw(), SETTINGS, root, {}, None).ask_choice
    assert in_project(root, plain_raw("mtg_next", "2026-12-15T09:00:00Z")).ask_choice


def test_choose_needs_a_project(root):
    pipeline.capture(plain_raw(), SETTINGS, root, {}, None)
    with pytest.raises(CSAError, match="no project"):
        pipeline.choose("wispr", "mtg_plain", "series", None, SETTINGS, root)


def test_cli_capture_asks_and_choose_answers(root, capsys):
    raw = plain_raw()
    path = root / "raw.json"
    path.write_text(json.dumps(raw))
    pipeline.capture(raw, SETTINGS, root, {}, None)
    pipeline.assign("wispr", "mtg_plain", "SAMP", None, None, SETTINGS, root)
    assert main(["capture", str(path), "--data-dir", str(root)]) == 0
    assert "csa choose mtg_plain once|series|client" in capsys.readouterr().out
    assert main(["choose", "mtg_plain", "client", "--data-dir", str(root)]) == 0
    assert "Always capture every Sample Co call" in capsys.readouterr().out
