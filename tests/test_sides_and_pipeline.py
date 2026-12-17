import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from csa import pipeline
from csa.__main__ import main
from csa.analysis.learning import RuleStore
from csa.analysis.sides import SideHints, lookup_name, resolve_sides
from csa.config import Settings
from csa.errors import CSAError
from csa.models import Participant, Side
from csa.setup.project import ProjectStore, validate_project
from csa.setup.tags import ProfileStore, TagStore, make_tag
from csa.sources import wispr
from csa.store import MeetingStore

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def raw(**meeting):
    base = {"id": "vdi1", "title": "Meeting", "start": "2026-12-15T05:33:00Z",
            "end": "2026-12-15T06:00:00Z", "has_transcript": True}
    base.update(meeting)
    return {"meeting": base, "participants": None, "fetched_at": "2026-12-15T07:00:00Z",
            "transcript": "[00:00:03] Priya: Hi all.\n[00:00:10] Dana: Dates are slipping again for us."}


@pytest.fixture
def root(tmp_path):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    project, problems, _ = validate_project(data, SETTINGS)
    assert not problems
    ProjectStore(tmp_path, SETTINGS).save(project)
    return tmp_path


# ---------- sides ----------

def test_client_provided_email_beats_wispr_relationship():
    m = wispr.parse_meeting(json.loads((FIXTURES / "meeting_ready.json").read_text()), SETTINGS,
                            now=NOW)
    m.participants.append(Participant("Priya N", Side.UNKNOWN, ["priya.nair@sampleco.example"],
                                      relationship="external"))
    resolve_sides(m, SETTINGS, SideHints({"priya.nair@sampleco.example": Side.IDEAS2IT}))
    p = m.participants[-1]
    assert (p.side, p.side_source) == (Side.IDEAS2IT, "people_email")


def test_pm_override_beats_everything():
    m = wispr.parse_meeting(json.loads((FIXTURES / "meeting_ready.json").read_text()), SETTINGS,
                            overrides={"Dana Smith": Side.IDEAS2IT}, now=NOW)
    resolve_sides(m, SETTINGS, SideHints({"dana@sampleco.example": Side.CLIENT}))
    assert {t.side for t in m.turns if t.speaker == "Dana Smith"} == {Side.IDEAS2IT}


def test_lookup_name_first_name_must_be_unique():
    sides = {"Dana Smith": Side.CLIENT, "Dana Ray": Side.IDEAS2IT, "Alex Lee": Side.CLIENT}
    assert lookup_name("Dana", sides) is None
    assert lookup_name("alex", sides) is Side.CLIENT
    assert lookup_name("Dana Ray", sides) is Side.IDEAS2IT


# ---------- pipeline ----------

def test_vdi_call_grouped_by_tag_and_sides_from_people(root):
    project = ProjectStore(root, SETTINGS).load("SAMP")
    TagStore(root).save(make_tag(project, "sprint-review",
                                 datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc), None))
    out = pipeline.capture(raw(), SETTINGS, root, {}, "priya@ideas2it.com")
    m = out.meeting
    assert (m.project_code, m.series_id, m.group_source) == ("SAMP", "sprint-review", "tag")
    assert m.client == "Sample Co"
    assert {t.speaker: t.side for t in m.turns} == {"Priya": Side.IDEAS2IT, "Dana": Side.CLIENT}


def test_unknown_call_goes_to_other_then_assign_learns(root):
    r = raw(id="unk1", start="2026-12-16T09:00:00Z", end="2026-12-16T09:20:00Z")
    r["transcript"] = "[00:00:03] Ravi: Hello.\n[00:00:09] Meena: Review the budget numbers today."
    out = pipeline.capture(r, SETTINGS, root, {}, None)
    assert out.meeting.project_code is None and out.meeting.group_source == "none"

    a = pipeline.assign("wispr", "unk1", "SAMP", "weekly-status", "priya@ideas2it.com",
                        SETTINGS, root, {"Meena": Side.CLIENT, "Ravi": Side.IDEAS2IT})
    assert (a.meeting.project_code, a.meeting.group_source) == ("SAMP", "pm")
    assert a.new_rules == 2                       # speaker meena + slot (title is generic)
    assert {(x.rule_type, x.value) for x in RuleStore(root).load_all()} >= {("speaker", "meena")}

    # Re-capturing never undoes the PM's choice, and keeps the PM's side choices.
    again = pipeline.capture(r, SETTINGS, root, {}, None)
    assert again.group is None and again.meeting.project_code == "SAMP"
    assert again.meeting.side_overrides == {"Meena": "client", "Ravi": "ideas2it"}

    # A new call with Meena now groups itself by the learned rule.
    r2 = raw(id="unk2", start="2026-12-21T12:00:00Z", end="2026-12-21T12:20:00Z")
    r2["transcript"] = "[00:00:05] Meena: Following up on the budget numbers."
    m2 = pipeline.capture(r2, SETTINGS, root, {}, None).meeting
    assert (m2.project_code, m2.group_source) == ("SAMP", "learned_rule")


def test_assign_rejects_unknown_series_and_people(root):
    pipeline.capture(raw(), SETTINGS, root, {}, None)
    with pytest.raises(CSAError, match="no series 'standup'"):
        pipeline.assign("wispr", "vdi1", "SAMP", "standup", None, SETTINGS, root)
    with pytest.raises(CSAError, match="Not in this call: Nobody"):
        pipeline.assign("wispr", "vdi1", "SAMP", None, None, SETTINGS, root, {"Nobody": Side.CLIENT})


def test_tag_validation(root):
    project = ProjectStore(root, SETTINGS).load("SAMP")
    with pytest.raises(CSAError, match="no series"):
        make_tag(project, "standup", NOW, None)
    with pytest.raises(CSAError, match="time zone"):
        make_tag(project, None, datetime(2026, 12, 15, 11, 0), None)


def test_profile_confirm(tmp_path):
    store = ProfileStore(tmp_path)
    assert store.load() is None
    p = store.confirm_wispr("PM@ideas2it.com", today=date(2026, 12, 16))
    assert store.load() == p and p.email == "pm@ideas2it.com"
    with pytest.raises(CSAError):
        store.confirm_wispr("pm")


# ---------- CLI ----------

def test_cli_setup_tag_capture_other_assign(tmp_path, capsys):
    d = ["--data-dir", str(tmp_path)]
    assert main(["project", "save", str(FIXTURES / "project_samp.json"), *d]) == 0
    assert "Project SAMP" in capsys.readouterr().out

    assert main(["tag", "SAMP", "--series", "sprint-review", "--at", "2026-12-15T11:00", *d]) == 0
    assert "does not start recording" in capsys.readouterr().out

    path = tmp_path / "vdi.json"
    path.write_text(json.dumps(raw()))
    assert main(["capture", str(path), *d]) == 0
    assert "Project:     SAMP / Sprint review (by tag, high confidence)" in capsys.readouterr().out

    r = raw(id="unk1", start="2026-12-16T09:00:00Z", end="2026-12-16T09:20:00Z")
    r["transcript"] = "Ravi: Hello there.\nMeena: Budget numbers please."
    path.write_text(json.dumps(r))
    assert main(["capture", str(path), *d]) == 0
    assert "Project:     Other" in capsys.readouterr().out
    assert main(["other", *d]) == 0
    assert "id unk1" in capsys.readouterr().out
    assert main(["assign", "unk1", "SAMP", "--client", "Meena", *d]) == 0
    assert "now in SAMP" in capsys.readouterr().out

    assert main(["project", "check", "SAMP", "--by", "dm@ideas2it.com", *d]) == 0
    assert main(["status", "--connector", str(tmp_path / "none.json"), *d]) == 0
    out = capsys.readouterr().out
    assert "[ok]   Projects" in out and "[todo] Notetaker settings" in out


def test_cli_project_save_lists_problems(tmp_path, capsys):
    bad = tmp_path / "p.json"
    bad.write_text(json.dumps({"project_code": "x"}))
    assert main(["project", "save", str(bad), "--data-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "Project setup needs fixing" in err and "client is missing" in err
