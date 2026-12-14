"""End-to-end runs of the real pipeline against tests/e2e/fake_agent.py."""

import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import git, worktree


def committed(run_id, name):
    return git("show", f"auto-improve/{run_id}:.auto-improve/{run_id}/{name}-{run_id}.md")


def test_successful_run_leaves_only_a_branch(cli, repo):
    code, out, run_id = cli("--plan", "claude", "--critique", "opencode", "--implement", "claude")

    assert code == 0
    assert git("log", "--format=%s", f"main..auto-improve/{run_id}").splitlines() == [
        f"Add auto-improve plan and critique (run {run_id})",
        "Add NOTES",
    ]
    assert len(git("worktree", "list").splitlines()) == 1
    assert not (worktree(run_id)).exists()
    assert "warning: the implementer made no commits" not in out


def test_critique_loop_stops_on_no_major_issues(cli):
    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                            "--rounds", "5")

    assert code == 0
    assert "round 1    REVISE" in out
    assert "round 2    NO_MAJOR_ISSUES" in out
    assert "round 3" not in out


def test_plan_and_critique_prompts_without_focus_have_no_guidance(cli):
    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert "<guidance>" not in committed(run_id, "improvements")
    assert "<guidance>" not in committed(run_id, "critique")


def test_focus_reaches_planner_and_first_critique_only(cli):
    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                            "--focus", "only look at ${BRANCH}")

    plan = committed(run_id, "improvements")
    critique = committed(run_id, "critique")
    assert plan.count("<guidance>") == 1
    assert plan.index("<guidance>") < plan.index("## REVISE PROMPT")
    assert critique.count("<guidance>") == 1
    assert f"only look at auto-improve/{run_id}" in plan
    assert git("log", "-1", "--format=%b", f"auto-improve/{run_id}") == \
        f"Focus:\nonly look at auto-improve/{run_id}"


def test_max_improvements_defaults_to_five(cli):
    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert "Write at most the top 5 as a plan" in committed(run_id, "improvements")


def test_max_improvements_reaches_plan_critique_revise_and_implement(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_LEAVE", "staged")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                            "--max-improvements", "3")

    plan = committed(run_id, "improvements")
    logs = worktree(run_id) / ".auto-improve" / run_id / "logs"
    implement = next(logs.glob("*-implement.cmd")).read_text()
    assert code == 0
    assert "Write at most the top 3 as a plan" in plan
    assert "Keep at most 3 numbered improvements" in plan
    assert "at most\n3 numbered improvements" in committed(run_id, "critique")
    assert "skip anything listed under \"Deferred\"" in implement


def test_max_improvements_must_be_positive(cli):
    with pytest.raises(SystemExit) as exc:
        cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
            "--dry-run", "--max-improvements", "0")

    assert exc.value.code == 2


def test_failed_run_keeps_worktree_and_watch_replays_it(ai, cli, repo, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_FAIL", "implement")
    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    ai.watch(run_id, poll=0)

    watched = capsys.readouterr().out
    assert code == 1
    assert (worktree(run_id)).is_dir()
    assert "→ Read README.md" in watched
    assert "== run failed: implement exited 1" in watched
    assert "    Error: fake failure" in watched


def test_cleanup_removes_worktree_and_branch(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")
    _, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    code, out, _ = cli("--cleanup", run_id)

    assert code == 0
    assert not (worktree(run_id)).exists()
    assert git("branch", "--list", f"auto-improve/{run_id}") == ""


def test_worktree_dir_moves_the_worktree(cli, repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")

    _, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                         "--worktree-dir", "../elsewhere")

    assert (tmp_path / "elsewhere" / f"project-{run_id}").is_dir()
    assert not worktree(run_id).exists()


def test_cleanup_finds_a_worktree_outside_the_default(cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")
    _, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                       "--worktree-dir", str(tmp_path / "elsewhere"))

    code, _, _ = cli("--cleanup", run_id)

    assert code == 0
    assert not (tmp_path / "elsewhere" / f"project-{run_id}").exists()


def test_staged_leftovers_are_not_swept_into_the_plan_commit(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_LEAVE", "staged")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    files = git("show", "--name-only", "--format=", f"auto-improve/{run_id}").splitlines()
    assert code == 0
    assert files and all(f.startswith(f".auto-improve/{run_id}/") for f in files)
    assert (worktree(run_id)).is_dir()
    assert "implementer left uncommitted changes" in out


def status(repo, run_id):
    return (worktree(run_id) / ".auto-improve" / run_id
            / "status").read_text()


def test_switched_branch_fails_the_run_and_keeps_worktree(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_LEAVE", "switched")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert f"not auto-improve/{run_id}" in out
    assert status(repo, run_id).startswith("failed: implementer left the worktree on elsewhere")


def test_detached_head_fails_the_run_and_keeps_worktree(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_LEAVE", "detached")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert f"not auto-improve/{run_id}" in out
    assert status(repo, run_id).startswith("failed: implementer left the worktree on a detached HEAD")


def test_worktree_path_collision_is_a_clean_error(ai, cli, repo, monkeypatch):
    monkeypatch.setattr(ai.uuid, "uuid4", lambda: SimpleNamespace(hex="deadbeef" * 4))
    worktree("deadbeef").mkdir(parents=True)
    (worktree("deadbeef") / "file").write_text("x\n")

    code, out, _ = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert "git worktree add" in out
    assert "already exists" in out


def test_unexpected_error_is_recorded_in_status(ai, cli, repo, monkeypatch):
    def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(ai.Run, "implement", boom)

    with pytest.raises(RuntimeError):
        cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    run_id = git("branch", "--list", "--format=%(refname:short)", "auto-improve/*").removeprefix(
        "auto-improve/")
    assert status(repo, run_id) == "failed: unexpected RuntimeError: boom\n"


def test_revise_that_leaves_the_plan_unchanged_fails_the_run(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP", "revise")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert status(repo, run_id).startswith("failed: planner did not update")
    assert status(repo, run_id).rstrip().endswith("even when asked again")


def test_critique_that_writes_nothing_fails_the_run(cli, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP", "critique")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert "critic did not write/update" in out
    assert "even when asked again" in out


def test_plan_that_writes_nothing_fails_the_run(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP", "plan")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 1
    assert status(repo, run_id).startswith("failed: planner did not write")


def test_plan_written_only_when_asked_again_continues_the_run(cli, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP_ONCE", "plan")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 0
    assert "[02] plan-retry" in out
    assert "Your last step was meant to write" in committed(run_id, "improvements")


def test_critique_written_only_when_asked_again_continues_the_run(cli, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP_ONCE", "critique")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 0
    assert f".auto-improve/{run_id}/critique-{run_id}.md missing or unchanged; asking again" in out
    assert "[03] critique-1-retry" in out
    assert "round 1    REVISE" in out
    assert "round 2    NO_MAJOR_ISSUES" in out


def test_revise_written_only_when_asked_again_continues_the_run(cli, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP_ONCE", "revise")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 0
    assert "[04] revise-1-retry" in out
    assert "Your last step was meant to write" in committed(run_id, "improvements")


def test_implementer_without_commits_warns(cli, monkeypatch):
    monkeypatch.setenv("FAKE_SKIP", "implement")

    code, out, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    assert code == 0
    assert "warning: the implementer made no commits" in out


def test_dry_run_creates_nothing(cli):
    code, out, _ = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                       "--dry-run")

    assert code == 0
    assert "<plan prompt>" in out
    assert "<planner session>" in out
    assert len(git("worktree", "list").splitlines()) == 1
    assert git("branch", "--list", "auto-improve/*") == ""


def test_setup_runs_in_worktree_with_source_repo(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")

    _, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                       "--setup", 'echo "$SOURCE_REPO" > from-setup.txt')

    written = (worktree(run_id) / "from-setup.txt").read_text()
    assert Path(written.strip()).resolve() == repo.resolve()


def test_failing_setup_fails_the_run(cli, repo):
    code, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                          "--setup", "exit 3")

    assert code == 1
    assert status(repo, run_id).startswith("failed: setup exited 3")


def test_missing_verdict_counts_as_revise(cli, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", "none")

    code, out, _ = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                       "--rounds", "1")

    assert code == 0
    assert "round 1    missing -> treated as REVISE" in out


def test_rounds_limit_stops_the_loop(cli, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", "none")

    code, out, _ = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                       "--rounds", "2")

    steps = re.findall(r"^\[\d+\] (\S+)", out, re.MULTILINE)
    assert code == 0
    assert steps == ["plan", "critique-1", "revise-1", "critique-2", "revise-2", "implement"]


def test_cleanup_refuses_a_running_run(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")
    _, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")
    (worktree(run_id) / ".auto-improve" / run_id / "status").write_text(f"running pid={os.getpid()}\n")

    code, out, _ = cli("--cleanup", run_id)

    assert code == 1
    assert "still running" in out
    assert worktree(run_id).is_dir()


def test_watch_after_success_points_to_branch(ai, cli):
    _, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude")

    with pytest.raises(ai.PipelineError, match="results are on branch"):
        ai.watch(run_id)


def test_watch_unknown_run(cli):
    code, out, _ = cli("--watch", "00000000")

    assert code == 1
    assert "no worktree found" in out


def test_cleanup_unknown_run(cli):
    code, out, _ = cli("--cleanup", "00000000")

    assert code == 1
    assert "nothing found" in out


def test_step_timeout_kills_a_hung_step(cli, repo, monkeypatch):
    monkeypatch.setenv("FAKE_DELAY", "5")
    started = time.monotonic()

    code, _, run_id = cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
                          "--step-timeout", "0.01")

    assert code == 1
    assert time.monotonic() - started < 4
    assert status(repo, run_id).startswith("failed: plan timed out")


def test_step_timeout_must_be_positive(cli):
    with pytest.raises(SystemExit) as exc:
        cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
            "--dry-run", "--step-timeout", "0")

    assert exc.value.code == 2


def test_step_timeout_rejects_negative(cli):
    with pytest.raises(SystemExit) as exc:
        cli("--plan", "claude", "--critique", "claude", "--implement", "claude",
            "--step-timeout", "-1")

    assert exc.value.code == 2


def write_config(repo, text):
    (repo / "auto-improve.toml").write_text(text)


PHASES = 'plan = "claude"\ncritique = "opencode"\nimplement = "claude"\n'


def test_config_supplies_phases(cli, repo):
    write_config(repo, PHASES)

    code, out, run_id = cli()

    assert code == 0
    assert "config     " in out
    assert "Write at most the top 5 as a plan" in committed(run_id, "improvements")


def test_config_max_improvements_reaches_the_plan(cli, repo):
    write_config(repo, PHASES + "max-improvements = 2\n")

    code, out, run_id = cli()

    assert "Write at most the top 2 as a plan" in committed(run_id, "improvements")


def test_flag_overrides_config(cli, repo):
    write_config(repo, PHASES + "max-improvements = 2\n")

    code, out, run_id = cli("--max-improvements", "4")

    assert "Write at most the top 4 as a plan" in committed(run_id, "improvements")


def test_config_focus_file_is_relative_to_repo_root(cli, repo, monkeypatch):
    write_config(repo, PHASES + 'focus = "@guidance.md"\n')
    (repo / "guidance.md").write_text("look only at docs\n")
    (repo / "sub").mkdir()
    monkeypatch.chdir(repo / "sub")

    code, out, run_id = cli()

    assert code == 0
    assert "look only at docs" in committed(run_id, "improvements")


def test_config_worktree_dir_is_relative_to_repo_root(cli, repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "plan")
    write_config(repo, PHASES + 'worktree-dir = "../from-config"\n')
    (repo / "sub").mkdir()
    monkeypatch.chdir(repo / "sub")

    _, _, run_id = cli()

    assert (tmp_path / "from-config" / f"project-{run_id}").is_dir()


def test_config_rejects_unknown_key(cli, repo):
    write_config(repo, PHASES + "max-improvment = 2\n")

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: unknown key max-improvment" in out


def test_config_rejects_yolo(cli, repo):
    write_config(repo, PHASES + "yolo = true\n")

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: unknown key yolo" in out


def test_config_rejects_bad_harness(cli, repo):
    write_config(repo, 'plan = "nope"\n')

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: argument --plan: unknown harness 'nope'" in out


def test_config_rejects_out_of_range_value(cli, repo):
    write_config(repo, "rounds = 0\n")

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: --rounds must be at least 1" in out


def test_config_rejects_list_value(cli, repo):
    write_config(repo, 'base = ["main"]\n')

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: base must be a string or number" in out


def test_config_rejects_malformed_toml(cli, repo):
    write_config(repo, "rounds = \n")

    code, out, run_id = cli()

    assert code == 1
    assert "auto-improve.toml: " in out


def test_generated_config_loads_back_as_the_defaults(ai, cli, repo):
    code, out, _ = cli("--generate-config")

    config = ai.load_config(repo)
    text = (repo / "auto-improve.toml").read_text()
    assert code == 0
    assert (config.rounds, config.max_improvements, config.base) == (2, 5, "main")
    assert config.worktree_dir == "~/.auto-improve/worktrees"
    assert (config.plan, config.step_timeout, config.focus, config.setup) == (None, None, None, None)
    assert set(ai.config_actions(ai.build_parser())) == {
        "plan", "critique", "implement", "rounds", "max-improvements", "step-timeout", "base",
        "focus", "setup", "worktree-dir",
    }
    assert "# plan = " in text
    assert "# step-timeout = " in text
    assert "yolo =" not in text


def test_generate_config_keeps_other_flags(cli, repo):
    cli("--generate-config", "--max-improvements", "3", "--plan", "claude:opus")

    text = (repo / "auto-improve.toml").read_text()
    assert "\nmax-improvements = 3\n" in text
    assert '\nplan = "claude:opus"\n' in text


def test_generate_config_never_overwrites(cli, repo):
    write_config(repo, "rounds = 3\n")

    code, out, _ = cli("--generate-config")

    assert code == 1
    assert "already exists" in out
    assert (repo / "auto-improve.toml").read_text() == "rounds = 3\n"


def test_uncommented_generated_config_runs(cli, repo):
    cli("--generate-config")
    path = repo / "auto-improve.toml"
    path.write_text(path.read_text().replace("# plan = ", "plan = ")
                    .replace("# critique = ", "critique = ").replace("# implement = ", "implement = "))

    code, out, _ = cli("--dry-run")

    assert code == 0
    assert "<plan prompt>" in out
