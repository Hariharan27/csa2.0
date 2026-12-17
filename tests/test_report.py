"""The HTML sentiment report: project cards, internal and Other groups, safe output."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csa import pipeline
from csa.__main__ import main
from csa.analysis.outcome import analyse_outcome
from csa.analysis.sentiment import rate_meeting
from csa.config import Settings
from csa.models import Side
from csa.output.report import build_report, render_html, write_report
from csa.setup.project import ProjectStore, validate_project
from csa.setup.tags import ProfileStore
from csa.sources import wispr
from csa.store import MeetingStore, OutcomeStore, RatingStore

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
INTERNAL_RAW = {
    "meeting": {"id": "mtg_int", "title": "Sample Co internal <sync>", "start": "2026-12-16T11:00:00Z",
                "end": "2026-12-16T11:30:00Z", "has_transcript": True, "shared": False,
                "share_link": "https://notes.example/shared/abc"},
    "transcript": "Priya Nair: Deploy waits for approval from the lead.\nSam Rao: I will set up the review tomorrow.",
    "participants": {"participants": [
        {"name": "Priya Nair", "emails": ["priya@ideas2it.com"], "relationship": "colleague"},
        {"name": "Sam Rao", "emails": ["sam@ideas2it.com"], "relationship": "colleague"}]},
    "fetched_at": "2026-12-17T12:00:00Z"}


@pytest.fixture
def root(tmp_path):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    project, problems, _ = validate_project(data, SETTINGS)
    assert not problems
    ProjectStore(tmp_path, SETTINGS).save(project)
    items, events = pipeline.load_calls_file(json.loads((FIXTURES / "calls_listing.json").read_text()))
    pipeline.list_calls(items, events, SETTINGS, tmp_path, now=NOW)

    raw = wispr.load_raw(FIXTURES / "meeting_ready.json")
    meeting = pipeline.capture(raw, SETTINGS, tmp_path, {"Sam": Side.IDEAS2IT}, None).meeting
    RatingStore(tmp_path).save(rate_meeting(meeting, {
        "meeting_id": meeting.meeting_id,
        "findings": [{"sign": "repeat_complaint", "quote": "the login delay is back again",
                      "note": "Login delay is back."}],
        "actions": ["Share the login fix plan with Dana by Friday."]}, now=NOW))

    internal = pipeline.capture(INTERNAL_RAW, SETTINGS, tmp_path, {}, None).meeting
    OutcomeStore(tmp_path).save(analyse_outcome(internal, {
        "meeting_id": "mtg_int", "summary": "Deploy and review <plan>.",
        "blockers": [{"text": "Deploy waits for approval.", "quote": "Deploy waits for approval"}],
        "actions": [{"text": "Set up the review.", "quote": "I will set up the review tomorrow",
                     "owner": "Sam Rao"}]}, now=NOW))
    return tmp_path


def test_groups_calls(root):
    data = build_report(SETTINGS, root, 7, now=NOW)
    samp = data.projects[0]
    assert (samp.code, samp.level) == ("SAMP", "concerned")
    statuses = {c.meeting_id: c.status for c in samp.calls}
    assert statuses["mtg_test_001"] == "rated" and statuses["mtg_list_1"] == "waiting"
    assert [c.meeting_id for c in data.internal] == ["mtg_int"]
    assert {c.meeting_id for c in data.other} == {"mtg_list_2", "mtg_list_3", "mtg_list_4"}
    assert data.summary() == "SAMP Concerned · Internal 1 · Other 3"


def test_window_leaves_out_old_calls(root):
    data = build_report(SETTINGS, root, 1, now=NOW)
    assert "mtg_test_001" not in {c.meeting_id for p in data.projects for c in p.calls}
    assert data.projects[0].level == "concerned"      # the latest rating still shows


def test_auto_off_shows_not_analysed(root):
    ProfileStore(root).update(auto_analyse=False)
    samp = build_report(SETTINGS, root, 7, now=NOW).projects[0]
    assert {c.meeting_id: c.status for c in samp.calls}["mtg_list_1"] == "not_analysed"


def test_html_is_escaped_and_self_contained(root):
    page = render_html(build_report(SETTINGS, root, 7, now=NOW))
    assert "internal &lt;sync&gt;" in page and "<sync>" not in page
    assert "review &lt;plan&gt;" in page
    assert "<script" not in page
    assert 'href="#p-SAMP"' in page and 'id="internal"' in page and 'id="other"' in page
    assert "the login delay is back again" in page
    assert 'href="https://notes.example/shared/abc"' in page
    assert "reported by our team" not in page        # no client risks in this call


def test_write_report_and_cli(root, tmp_path, capsys):
    out_dir = tmp_path / "reports"
    path = write_report(build_report(SETTINGS, root, 7, now=NOW), out_dir, "2026-12-17")
    assert path.name == "client-pulse-2026-12-17.html" and (out_dir / "latest.html").exists()
    assert main(["report", "--days", "400", "--out", str(out_dir), "--data-dir", str(root)]) == 0
    out = capsys.readouterr().out
    assert "Summary: SAMP Concerned" in out and "Waiting:" in out
