import pytest


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Never let a test touch the real ~/.csa."""
    monkeypatch.setenv("CSA_HOME", str(tmp_path / "csa-home"))
    for name in ("CSA_DATA_DIR", "CSA_RUNS_DIR"):
        monkeypatch.delenv(name, raising=False)
