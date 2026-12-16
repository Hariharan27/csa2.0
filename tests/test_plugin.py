import json
import os
import subprocess
from pathlib import Path

import csa

ROOT = Path(__file__).resolve().parents[1]


def test_versions_agree():
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    entry = next(p for p in market["plugins"] if p["name"] == plugin["name"])
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert plugin["version"] == entry["version"] == csa.__version__
    assert f'version = "{csa.__version__}"' in pyproject


def test_every_skill_uses_the_plugin_command():
    for skill in (ROOT / "skills").glob("*/SKILL.md"):
        text = skill.read_text()
        assert "python3 -m csa" not in text, skill
        assert "/../../bin/csa" in text, skill
        assert (skill.parent / "../../bin/csa").resolve() == ROOT / "bin" / "csa"


def test_launcher_runs_from_any_folder(tmp_path):
    env = {**os.environ, "CSA_HOME": str(tmp_path / "home")}
    out = subprocess.run([str(ROOT / "bin" / "csa"), "where"], cwd=tmp_path, env=env,
                         capture_output=True, text=True, check=True).stdout
    assert f"data: {tmp_path / 'home' / 'data'}" in out
