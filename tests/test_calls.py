import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csa import pipeline
from csa.__main__ import main
from csa.calls import CallIndex
from csa.config import Settings
from csa.errors import CSAError, SourceSchemaError
from csa.models import Side
from csa.setup.draft import draft_from_call
from csa.setup.project import ProjectStore, validate_project
from csa.sources import wispr

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def listing():
    data = json.loads((FIXTURES / "calls_listing.json").read_text())
    return pipeline.load_calls_file(data)


@pytest.fixture
def root(tmp_path):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    project, problems, _ = validate_project(data, SETTINGS)
    assert not problems
    ProjectStore(tmp_path, SETTINGS).save(project)
    return tmp_path


def by_id(view):
    return {e.meeting_id: e for e in view.listed}


# ---------- parsing ----------

def test_parse_listing_reads_attendees(listing):
    items, _ = listing
    mid, title, start, end, has_t, people = wispr.parse_listing(items[1])
    assert (mid, title, has_t, end is not None) == ("mtg_list_2", "Meeting", True, True)
    assert ("Meena Iyer", "meena@acme.example") in people      # email given as a list


def test_parse_listing_rejects_bad_entries():
    with pytest.raises(SourceSchemaError):
        wispr.parse_listing({"title": "no id", "start": "2026-12-15T05:30:00Z"})
    with pytest.raises(SourceSchemaError):
        wispr.parse_listing({"id": "x", "start": "2026-12-15 11:00"})   # no time zone


def test_calls_file_needs_meetings_list():
    with pytest.raises(CSAError, match="meetings"):
        pipeline.load_calls_file({"upcoming": None})


# ---------- mapping ----------

def test_calls_map_by_title_and_rest_go_to_other(root, listing):
    view = pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    calls = by_id(view)
    assert (calls["mtg_list_1"].project_code, calls["mtg_list_1"].series_id,
            calls["mtg_list_1"].group_source) == ("SAMP", "sprint-review", "title")
    assert {e.meeting_id for e in view.other} == {"mtg_list_2", "mtg_list_3", "mtg_list_4"}
    assert [u.project_code for u in view.upcoming] == [None, "SAMP"]   # sorted by time


def test_listing_twice_is_idempotent(root, listing):
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    first = {e.meeting_id: e.to_dict() for e in CallIndex(root).load_all()}
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    assert {e.meeting_id: e.to_dict() for e in CallIndex(root).load_all()} == first


def test_new_project_from_call_moves_matching_calls(root, listing):
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    meeting = pipeline.find_call("wispr", "mtg_list_2", SETTINGS, root)
    draft, missing, unsure = draft_from_call(meeting, SETTINGS, "priya@ideas2it.com",
                                             recurring=True)
    assert draft["client_domains"] == ["acme.example"]           # gmail.com left out
    assert [p["name"] for p in draft["ideas2it_team"]] == ["Priya Nair"]
    assert {p["name"] for p in draft["client_team"]} == {"Ravi Kumar", "Meena Iyer", "Pat Doe"}
    assert draft["series"] == [{"name": "Weekly call", "weekday": "wed", "start_time": "14:30"}]
    assert set(missing) == {"project_code", "name", "client", "stage", "spoken_names"}
    assert unsure == []

    draft.update(project_code="ACME", name="Acme portal", client="Acme Corp", stage="build",
                 spoken_names=["Acme"])
    project, problems, _ = validate_project(draft, SETTINGS)
    assert not problems, problems
    ProjectStore(root, SETTINGS).save(project)
    moves = pipeline.regroup(SETTINGS, root)
    assert {(m.entry.meeting_id, m.new_code) for m in moves} == {
        ("mtg_list_2", "ACME"), ("mtg_list_3", "ACME")}

    out = pipeline.assign("wispr", "mtg_list_2", "ACME", None, None, SETTINGS, root)
    assert (out.meeting.group_source, out.meeting.series_id) == ("pm", "weekly-call")


def test_pm_choice_survives_listing_capture_and_regroup(root, listing):
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    pipeline.assign("wispr", "mtg_list_4", "SAMP", None, None, SETTINGS, root)
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    pipeline.regroup(SETTINGS, root)
    entry = CallIndex(root).get("wispr", "mtg_list_4")
    assert (entry.project_code, entry.group_source) == ("SAMP", "pm")

    raw = {"meeting": {"id": "mtg_list_4", "title": "Quick call", "start": "2026-12-17T10:00:00Z",
                       "end": "2026-12-17T10:20:00Z", "has_transcript": True},
           "transcript": "Lee Wong: The release slipped again this week.", "participants": None}
    out = pipeline.capture(raw, SETTINGS, root, {}, None)
    assert (out.meeting.project_code, out.group) == ("SAMP", None)
    assert CallIndex(root).get("wispr", "mtg_list_4").captured is True


def test_assign_learns_from_attendees(root, listing):
    pipeline.list_calls(*listing, SETTINGS, root, now=NOW)
    out = pipeline.assign("wispr", "mtg_list_4", "SAMP", None, None, SETTINGS, root,
                          {"Lee Wong": Side.CLIENT})
    assert out.new_rules >= 1                                    # speaker rule for Lee Wong


def test_unknown_call_id(root):
    with pytest.raises(CSAError, match="List your calls"):
        pipeline.assign("wispr", "nope", "SAMP", None, None, SETTINGS, root)


# ---------- CLI ----------

def test_cli_calls_draft_and_other(tmp_path, capsys):
    d = ["--data-dir", str(tmp_path)]
    assert main(["project", "save", str(FIXTURES / "project_samp.json"), *d]) == 0
    assert main(["calls", str(FIXTURES / "calls_listing.json"), *d]) == 0
    out = capsys.readouterr().out
    assert "-> SAMP / Sprint review (title)" in out and "Other: 3 call(s)" in out
    assert "Next: sort the Other calls" in out

    draft = tmp_path / "draft.json"
    assert main(["project", "draft", "mtg_list_2", "--recurring", "--pm", "priya@ideas2it.com",
                 "--out", str(draft), *d]) == 0
    out = capsys.readouterr().out
    assert "client domains: acme.example" in out and "Still needed:" in out

    data = json.loads(draft.read_text())
    data.update(project_code="ACME", name="Acme portal", client="Acme Corp", stage="build",
                spoken_names=["Acme"])
    draft.write_text(json.dumps(data))
    assert main(["project", "save", str(draft), *d]) == 0
    assert "Moved: Meeting (mtg_list_2) Other -> ACME" in capsys.readouterr().out
    assert main(["other", *d]) == 0
    assert "Other: 1 call(s)" in capsys.readouterr().out


def test_attendees_as_plain_names_like_real_wispr():
    item = {"id": "m9", "title": "Status", "start": "2026-12-16T10:30:00Z", "has_transcript": True,
            "attendees": ["Ashok M", "Hariharan S",
                          "...(10 more attendees, use get_meeting with meeting_id=m9)..."]}
    *_, people = wispr.parse_listing(item)
    assert people == [("Ashok M", None), ("Hariharan S", None)]
