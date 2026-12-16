import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from csa.config import Settings
from csa.errors import RawInputError, SourceSchemaError
from csa.models import Side, TranscriptStatus
from csa.sources import wispr

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="UTC",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def raw():
    return wispr.load_raw(FIXTURES / "meeting_ready.json")


def test_parses_core_fields(raw):
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    assert m.meeting_id == "mtg_test_001"
    assert m.source == "wispr"
    assert m.title == "Weekly sync - Sample Co"
    assert m.start_time == datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc)
    assert m.date == "2026-12-15" and m.week == "2026-W51"
    assert m.transcript_status is TranscriptStatus.READY
    assert m.captured_at == datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc)


def test_sides_from_relationship_and_unknown_speaker(raw):
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    sides = {t.speaker: t.side for t in m.turns}
    assert sides == {"Priya Nair": Side.IDEAS2IT, "Dana Smith": Side.CLIENT, "Sam": Side.UNKNOWN}
    assert m.unknown_speakers == ["Sam"]
    dana = next(p for p in m.participants if p.name == "Dana Smith")
    assert dana.side_source == "relationship"


def test_domain_used_when_relationship_unknown(raw):
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    alex = next(p for p in m.participants if p.name == "Alex Lee")
    assert alex.side is Side.CLIENT and alex.side_source == "domain"


def test_override_wins(raw):
    m = wispr.parse_meeting(raw, SETTINGS, overrides={"sam": Side.IDEAS2IT}, now=NOW)
    assert m.unknown_speakers == []
    assert {t.side for t in m.turns if t.speaker == "Sam"} == {Side.IDEAS2IT}


def test_first_name_speaker_matches_unique_participant(raw):
    raw["transcript"] = "Dana: Hello."
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    assert m.turns[0].side is Side.CLIENT


def test_client_turns_only_client(raw):
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    assert {t.speaker for t in m.client_turns()} == {"Dana Smith"}


def test_wrapped_record_is_unwrapped(raw):
    raw["meeting"] = {"meeting": raw["meeting"]}
    assert wispr.parse_meeting(raw, SETTINGS, now=NOW).meeting_id == "mtg_test_001"


def test_missing_id_raises(raw):
    del raw["meeting"]["id"]
    with pytest.raises(SourceSchemaError, match="missing meeting id"):
        wispr.parse_meeting(raw, SETTINGS, now=NOW)


@pytest.mark.parametrize("value", [None, "", "yesterday", "2026-12-15T05:30:00"])
def test_bad_start_time_raises(raw, value):
    raw["meeting"]["start"] = value
    with pytest.raises(SourceSchemaError):
        wispr.parse_meeting(raw, SETTINGS, now=NOW)


def test_end_before_start_raises(raw):
    raw["meeting"]["end"] = "2026-12-15T05:00:00Z"
    with pytest.raises(SourceSchemaError, match="before start"):
        wispr.parse_meeting(raw, SETTINGS, now=NOW)


def test_transcript_flagged_but_not_saved_raises(raw):
    raw["transcript"] = None
    with pytest.raises(RawInputError, match="none was saved"):
        wispr.parse_meeting(raw, SETTINGS, now=NOW)


def test_recent_meeting_without_transcript_is_processing(raw):
    raw["transcript"] = None
    raw["meeting"]["has_transcript"] = False
    soon = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)
    assert wispr.parse_meeting(raw, SETTINGS, now=soon).transcript_status is TranscriptStatus.PROCESSING


def test_old_meeting_without_transcript_is_none(raw):
    raw["transcript"] = None
    raw["meeting"]["has_transcript"] = False
    later = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc) + timedelta(hours=3)
    assert wispr.parse_meeting(raw, SETTINGS, now=later).transcript_status is TranscriptStatus.NONE


def test_shared_meeting_without_participants(raw):
    raw["participants"] = None
    raw["meeting"]["shared"] = True
    raw["meeting"]["owner"] = {"name": "Other PM"}
    m = wispr.parse_meeting(raw, SETTINGS, now=NOW)
    assert m.shared and m.owner_name == "Other PM"
    assert set(m.unknown_speakers) == {"Priya Nair", "Dana Smith", "Sam"}


def test_participants_without_list_raises(raw):
    raw["participants"] = {"user": {}}
    with pytest.raises(SourceSchemaError, match="no participants list"):
        wispr.parse_meeting(raw, SETTINGS, now=NOW)


def test_parse_is_deterministic(raw):
    a = wispr.parse_meeting(copy.deepcopy(raw), SETTINGS, now=NOW).to_dict()
    b = wispr.parse_meeting(copy.deepcopy(raw), SETTINGS, now=NOW).to_dict()
    assert a == b


@pytest.mark.parametrize("content,match", [
    ("not json", "not valid JSON"),
    ("[]", "JSON object"),
    ('{"transcript": "x"}', '"meeting" object'),
    ('{"meeting": {}, "transcript": 5}', "string or null"),
    ('{"meeting": {}, "participants": []}', "object or null"),
])
def test_load_raw_rejects_bad_files(tmp_path, content, match):
    path = tmp_path / "raw.json"
    path.write_text(content)
    with pytest.raises(RawInputError, match=match):
        wispr.load_raw(path)


def test_load_raw_missing_file(tmp_path):
    with pytest.raises(RawInputError, match="not found"):
        wispr.load_raw(tmp_path / "nope.json")
