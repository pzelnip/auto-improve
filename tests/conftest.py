import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FAKE_AGENT = Path(__file__).parent / "e2e" / "fake_agent.py"


@pytest.fixture
def ai():
    """A fresh copy of the auto_improve module, so per-test monkeypatching stays isolated."""
    spec = importlib.util.spec_from_file_location("auto_improve", ROOT / "auto_improve.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A throwaway git repo with one commit on main, used as the working directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
    (root / "README.md").write_text("readme\n")
    subprocess.run(["git", "add", "README.md"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], check=True)
    return root


@pytest.fixture
def cli(ai, repo, monkeypatch, capsys):
    """Run auto-improve in-process with every harness replaced by the fake agent.

    Returns (exit_code, output, run_id): output is stdout followed by stderr, and run_id is None
    if no run was started.
    """
    def fake_cmd(prompt, model, session, yolo):
        return [sys.executable, str(FAKE_AGENT), prompt, *([session] if session else [])]

    monkeypatch.setitem(ai.TOOLS, "claude", fake_cmd)
    monkeypatch.setitem(ai.TOOLS, "opencode", fake_cmd)
    monkeypatch.setattr(ai.shutil, "which", lambda name: name)

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["auto-improve", *argv])
        code = ai.main()
        captured = capsys.readouterr()
        out = captured.out + captured.err
        match = re.search(r"^run id +([0-9a-f]+)", out, re.MULTILINE)
        return code, out, match.group(1) if match else None

    return run


def git(*argv):
    return subprocess.run(["git", *argv], check=True, capture_output=True, text=True).stdout.strip()


def worktree(run_id):
    """Where a run's worktree goes by default, under the test's HOME."""
    return Path(os.environ["HOME"]) / ".auto-improve" / "worktrees" / f"project-{run_id}"
