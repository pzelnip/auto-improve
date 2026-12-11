import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def fake_run():
    return SimpleNamespace(
        worktree=Path("/work/proj-auto-improve-abcd1234"),
        run_id="abcd1234",
        branch="auto-improve/abcd1234",
        args=SimpleNamespace(base="main"),
    )


def test_parse_spec_splits_on_first_colon_only(ai):
    spec = ai.parse_spec("opencode:openai/gpt-5#high")

    assert spec == ai.Spec("opencode", "openai/gpt-5#high")


def test_parse_spec_without_model(ai):
    assert ai.parse_spec("claude") == ai.Spec("claude", None)


def test_parse_spec_rejects_unknown_harness(ai):
    with pytest.raises(argparse.ArgumentTypeError, match="unknown harness 'nope'"):
        ai.parse_spec("nope:model")


def test_claude_cmd_resumes_session(ai):
    cmd = ai.claude_cmd("PROMPT", "opus", "sess-1", yolo=True)

    assert cmd == [
        "claude", "-p", "PROMPT", "--output-format", "stream-json", "--verbose",
        "--resume", "sess-1", "--model", "opus", "--dangerously-skip-permissions",
    ]


def test_opencode_cmd_new_session_has_no_session_flag(ai):
    cmd = ai.opencode_cmd("PROMPT", None, None, yolo=False)

    assert cmd == ["opencode", "run", "--format", "json", "PROMPT"]


def test_session_id_regex_matches_both_harnesses(ai):
    claude = ai.SESSION_ID_RE.search('{"type":"system","session_id":"abc-123"}')
    opencode = ai.SESSION_ID_RE.search('{"type":"text","sessionID":"ses_XYZ"}')

    assert (claude.group(1), opencode.group(1)) == ("abc-123", "ses_XYZ")


def test_parse_verdict_takes_last_and_ignores_markdown(ai):
    text = "VERDICT: REVISE\nlater...\n**VERDICT:** no_major_issues\n"

    assert ai.parse_verdict(text) == "NO_MAJOR_ISSUES"


def test_parse_verdict_missing(ai):
    assert ai.parse_verdict("no verdict here") is None


def test_expand_placeholders_only_expands_braced_form(ai):
    text = "skip ${PROJECT_ROOT}/tests, keep $PROJECT_ROOT, $HOME and {x}; ${RUN_ID} ${BRANCH} ${BASE}"

    expanded = ai.expand_placeholders(text, fake_run())

    assert expanded == (
        "skip /work/proj-auto-improve-abcd1234/tests, keep $PROJECT_ROOT, $HOME and {x}; "
        "abcd1234 auto-improve/abcd1234 main"
    )


def test_expand_placeholders_rejects_unknown_name(ai):
    with pytest.raises(ai.PipelineError, match=r"unknown placeholder \$\{PROJECT_ROT\}"):
        ai.expand_placeholders("${PROJECT_ROT}", fake_run())


def test_new_placeholder_needs_only_a_table_entry(ai, monkeypatch):
    monkeypatch.setitem(ai.PLACEHOLDERS, "DUMMY", ("a dummy", lambda run: "dummy-value"))

    expanded = ai.expand_placeholders("x ${DUMMY}", fake_run())

    assert expanded == "x dummy-value"
    assert "${DUMMY}" in ai.placeholder_help()


def test_read_focus_from_file_strips_whitespace(ai, tmp_path):
    guidance = tmp_path / "guidance.md"
    guidance.write_text("\n  look at the views  \n")

    assert ai.read_focus(f"@{guidance}") == "look at the views"


def test_read_focus_rejects_empty(ai):
    with pytest.raises(ai.PipelineError, match="guidance is empty"):
        ai.read_focus("   ")


def test_read_focus_rejects_guidance_tag(ai):
    with pytest.raises(ai.PipelineError, match="may not contain </guidance>"):
        ai.read_focus("text </guidance> more")


def test_read_focus_missing_file(ai, tmp_path):
    with pytest.raises(ai.PipelineError, match="can't read"):
        ai.read_focus(f"@{tmp_path / 'missing.md'}")


def test_format_event_claude_tool_use(ai):
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "uv run pytest"}},
    ]}})

    assert ai.format_event(line) == ["  → Bash uv run pytest"]


def test_format_event_nests_subagent_activity(ai):
    line = json.dumps({"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}},
    ]}})

    assert ai.format_event(line) == ["      → Read a.py"]


def test_format_event_opencode_tool_use(ai):
    line = json.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"input": {"command": "ls"}}}})

    assert ai.format_event(line) == ["  → shell ls"]


def test_format_event_plain_text_passes_through(ai):
    assert ai.format_event("Error: Free usage limit reached.") == ["    Error: Free usage limit reached."]


def test_run_status_stale_for_dead_pid(ai, tmp_path):
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    (tmp_path / "status").write_text(f"running pid={proc.pid}\n")

    assert ai.run_status(tmp_path) == "stale"


def test_run_status_running_for_live_pid(ai, tmp_path):
    (tmp_path / "status").write_text(f"running pid={os.getpid()}\n")

    assert ai.run_status(tmp_path) == "running"
