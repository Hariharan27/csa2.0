"""Which calls still need analysing, and what kind of analysis each needs."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csa import pipeline
from csa.__main__ import main
from csa.config import Settings
from csa.models import Meeting, Outcome, TranscriptStatus
from csa.setup.project import ProjectStore, validate_project
from csa.setup.tags import ProfileStore
from csa.store import OutcomeStore

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
INTERNAL = {"id": "mtg_int", "title": "Sample Co internal sync", "start": "2026-12-16T11:00:00Z",
            "end": "2026-12-16T11:30:00Z", "has_transcript": True,
            "attendees": [{"name": "Priya Nair", "email": "priya@ideas2it.com"},
                          {"name": "Sam Rao", "email": "sam@ideas2it.com"}]}
OLD = {**INTERNAL, "id": "mtg_old", "start": "2026-11-01T11:00:00Z", "end": "2026-11-01T11:30:00Z"}


@pytest.fixture
def root(tmp_path):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    project, problems, _ = validate_project(data, SETTINGS)
    assert not problems
    ProjectStore(tmp_path, SETTINGS).save(project)
    items, events = pipeline.load_calls_file(json.loads((FIXTURES / "calls_listing.json").read_text()))
    pipeline.list_calls(items + [INTERNAL, OLD], events, SETTINGS, tmp_path, now=NOW)
    return tmp_path


def kinds(view):
    return {p.entry.meeting_id: p.kind for p in view.to_analyse}


def test_lists_project_calls_with_their_kind(root):
    view = pipeline.pending_analysis(SETTINGS, root, 7, now=NOW)
    assert kinds(view) == {"mtg_list_1": "client", "mtg_int": "internal"}   # old call left out
    assert view.other == 3 and view.auto_off == []        # mtg_list_2, 3 and 4


def test_analysed_call_is_not_listed_again(root):
    OutcomeStore(root).save(Outcome("mtg_int", "wispr", "SAMP", "2026-W51", "x", [], "h"))
    assert "mtg_int" not in kinds(pipeline.pending_analysis(SETTINGS, root, 7, now=NOW))


def test_auto_off_moves_calls_aside_and_project_can_override(root):
    ProfileStore(root).update(auto_analyse=False)
    view = pipeline.pending_analysis(SETTINGS, root, 7, now=NOW)
    assert view.to_analyse == [] and len(view.auto_off) == 2
    store = ProjectStore(root, SETTINGS)
    project = store.load("SAMP")
    project.auto_analyse = True
    store.save(project)
    assert len(pipeline.pending_analysis(SETTINGS, root, 7, now=NOW).to_analyse) == 2


def test_filter_by_project(root):
    assert pipeline.pending_analysis(SETTINGS, root, 7, now=NOW, codes={"NOPE"}).to_analyse == []


def test_cli_pending_json(root, capsys):
    ProfileStore(root).update(auto_analyse=False)
    assert main(["pending", "--days", "400", "--data-dir", str(root)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["analyse"] == [] and {r["meeting_id"] for r in out["auto_off"]} >= {"mtg_int"}
    assert main(["pending", "--days", "400", "--all", "--data-dir", str(root)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {r["meeting_id"] for r in out["analyse"]} == {"mtg_list_1", "mtg_int", "mtg_old"}
    assert out["auto_off"] == []
