import json
from datetime import datetime, timezone
from pathlib import Path

from csa.__main__ import main
from csa.config import Settings
from csa.sources import wispr
from csa.store import MeetingStore, SaveResult

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="UTC",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def _meeting(**changes):
    raw = wispr.load_raw(FIXTURES / "meeting_ready.json")
    raw.update(changes)
    return wispr.parse_meeting(raw, SETTINGS, now=NOW)


def test_save_is_idempotent(tmp_path):
    store = MeetingStore(tmp_path)
    assert store.save(_meeting()) is SaveResult.CREATED
    first = store.path_for(_meeting()).read_text()
    assert store.save(_meeting(fetched_at="2026-12-15T09:00:00Z")) is SaveResult.UNCHANGED
    assert store.path_for(_meeting()).read_text() == first
    assert len(list((tmp_path / "meetings").iterdir())) == 1


def test_update_keeps_first_captured_at(tmp_path):
    store = MeetingStore(tmp_path)
    store.save(_meeting())
    changed = _meeting(transcript="Dana Smith: All good now.", fetched_at="2026-12-15T09:00:00Z")
    assert store.save(changed) is SaveResult.UPDATED
    saved = json.loads(store.path_for(changed).read_text())
    assert saved["captured_at"] == "2026-12-15T07:00:00Z"
    assert saved["turns"][0]["text"] == "All good now."


def test_unsafe_id_gets_hashed_filename(tmp_path):
    m = _meeting()
    m.meeting_id = "../../etc/passwd"
    path = MeetingStore(tmp_path).path_for(m)
    assert path.parent == tmp_path / "meetings"
    assert ".." not in path.name


def test_cli_capture_ok(tmp_path, capsys):
    code = main(["capture", str(FIXTURES / "meeting_ready.json"),
                 "--data-dir", str(tmp_path), "--internal", "Sam", "--show-transcript"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Weekly sync - Sample Co" in out
    assert "Dana Smith (client): Thanks." in out
    assert "Unknown side" not in out


def test_cli_reports_unknown_speakers(tmp_path, capsys):
    assert main(["capture", str(FIXTURES / "meeting_ready.json"), "--data-dir", str(tmp_path)]) == 0
    assert "Unknown side for: Sam" in capsys.readouterr().out


def test_cli_bad_input_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["capture", str(bad), "--data-dir", str(tmp_path)]) == 2
    assert "Error:" in capsys.readouterr().err


def test_transcript_text_not_logged(tmp_path, capsys):
    main(["-v", "capture", str(FIXTURES / "meeting_ready.json"), "--data-dir", str(tmp_path)])
    assert "login delay" not in capsys.readouterr().err


def test_home_folder_holds_data_and_runs(tmp_path, monkeypatch):
    from csa.config import load_settings
    monkeypatch.setenv("CSA_HOME", str(tmp_path / "h"))
    s = load_settings()
    assert (s.data_dir, s.runs_dir) == (tmp_path / "h" / "data", tmp_path / "h" / "runs")
    monkeypatch.setenv("CSA_DATA_DIR", str(tmp_path / "d"))
    assert load_settings().data_dir == tmp_path / "d"
