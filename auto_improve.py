#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Unattended improvement pipeline: plan -> critique <-> revise -> implement.

Each phase runs a terminal agent harness headlessly, chosen per phase as
`harness[:model]`. The model string is passed verbatim to the harness's own
--model flag. All work happens in a fresh git worktree on a new branch; the
plan, critiques and logs are left in `.auto-improve/` inside that worktree
(self-ignored, never committed).

Example:
    tools/auto_improve.py --plan claude:opus --critique opencode:openai/gpt-5 \\
        --implement claude:sonnet --rounds 2 \\
        --setup 'cp "$SOURCE_REPO/.env" .env && make setup'
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# --- Harnesses --------------------------------------------------------------
# Adding a harness = one function returning an argv, plus an entry in TOOLS.
# `session` is None to start a new session, or an ID to resume. New sessions
# get their ID from the harness itself: each harness must print JSON events
# containing it (see SESSION_ID_RE), which also makes the logs stream live.
# Don't invent IDs client-side: opencode's free service rejects them.

CLAUDE_ALLOWED_TOOLS = ",".join(
    [
        "Read", "Edit", "Write", "Glob", "Grep", "Agent", "TodoWrite",
        "Bash(git:*)", "Bash(uv:*)", "Bash(make:*)", "Bash(python:*)",
        "Bash(python3:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)",
        "Bash(tail:*)", "Bash(grep:*)", "Bash(find:*)", "Bash(wc:*)",
        "Bash(sed -n:*)", "Bash(diff:*)", "Bash(mkdir:*)",
    ]
)


def claude_cmd(prompt: str, model: str | None, session: str | None, yolo: bool) -> list[str]:
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose"]
    if session:
        cmd += ["--resume", session]
    if model:
        cmd += ["--model", model]
    if yolo:
        cmd.append("--dangerously-skip-permissions")
    else:
        cmd += ["--permission-mode", "acceptEdits", "--allowedTools", CLAUDE_ALLOWED_TOOLS]
    return cmd


def opencode_cmd(prompt: str, model: str | None, session: str | None, yolo: bool) -> list[str]:
    cmd = ["opencode", "run", "--format", "json"]
    if session:
        cmd += ["--session", session]
    if model:
        cmd += ["--model", model]
    if yolo:
        cmd.append("--auto")
    cmd.append(prompt)
    return cmd


TOOLS = {"claude": claude_cmd, "opencode": opencode_cmd}

# claude: "session_id": "...", opencode: "sessionID": "ses_..."
SESSION_ID_RE = re.compile(r'"session_?id"\s*:\s*"([^"]+)"', re.IGNORECASE)


# --- Prompts ----------------------------------------------------------------

PREAMBLE = """\
You are running unattended as one step of an automated pipeline; nobody can
answer questions or approve anything. The working tree is clean (apart from
ignored files) on branch {branch}. Never ask for confirmation: make reasonable
decisions yourself and note them where relevant.
"""

PLAN_PROMPT = """\
Examine this project. Identify areas of improvement. Write them as a plan to
{plan}: one numbered section per improvement, each with its rationale, the
files it touches, and how to verify it. Do not change any other files.
"""

CRITIQUE_PROMPT = """\
{plan} contains a plan of improvements for this project. Critique it against
the actual codebase: wrong assumptions, risky or low-value items, missing
steps, ordering problems, better alternatives. Write the critique to
{critique}. Do not change any other files.

End the critique with exactly one final line, either
`VERDICT: REVISE` or `VERDICT: NO_MAJOR_ISSUES`.
"""

RECRITIQUE_PROMPT = """\
{plan} has been revised in response to your critique. Re-examine it against
the codebase and overwrite {critique} with your updated critique. Do not
change any other files.

End the critique with exactly one final line, either
`VERDICT: REVISE` or `VERDICT: NO_MAJOR_ISSUES`.
"""

REVISE_PROMPT = """\
{critique} contains a critique of the plan in {plan}. Incorporate that
feedback into {plan}. Where you deliberately don't take a point, record it
and why in a "Rejected feedback" section at the end of the plan. Do not
change any other files.
"""

IMPLEMENT_PROMPT = """\
{plan} contains a plan for a number of improvements to this project.
Implement it.

- Make each improvement a separate, isolated commit with a clear message.
- Run the project's tests (see its CLAUDE.md / README) before each commit.
- Where items are independent, parallelize with subagents if you can, but
  make all commits yourself so they stay separate and in order.
- Never commit anything under .auto-improve/.
- If an item can't be made to work with passing tests, drop it and explain
  why in {notes}.
- Leave the working tree clean when you finish.
"""


# --- Pipeline ---------------------------------------------------------------

VERDICT_RE = re.compile(r"VERDICT:\W*(REVISE|NO_MAJOR_ISSUES)\b", re.IGNORECASE)


def parse_verdict(text: str) -> str | None:
    """Last VERDICT in the text, upper-cased, or None if there isn't one."""
    matches = VERDICT_RE.findall(text)
    return matches[-1].upper() if matches else None


@dataclass(frozen=True)
class Spec:
    harness: str
    model: str | None

    def __str__(self) -> str:
        return f"{self.harness}:{self.model}" if self.model else self.harness


def parse_spec(value: str) -> Spec:
    harness, _, model = value.partition(":")
    if harness not in TOOLS:
        raise argparse.ArgumentTypeError(
            f"unknown harness {harness!r} (known: {', '.join(TOOLS)})"
        )
    return Spec(harness, model or None)


class PipelineError(Exception):
    pass


@dataclass
class Run:
    args: argparse.Namespace
    repo: Path
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    step: int = 0
    verdicts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.branch = f"auto-improve/{self.run_id}"
        self.worktree = self.repo.parent / f"{self.repo.name}-auto-improve-{self.run_id}"
        self.art_rel = Path(".auto-improve")
        self.art = self.worktree / self.art_rel
        self.logs = self.art / "logs"
        self.plan_rel = self.art_rel / f"improvements-{self.run_id}.md"
        self.critique_rel = self.art_rel / f"critique-{self.run_id}.md"
        self.notes_rel = self.art_rel / f"implementation-notes-{self.run_id}.md"
        # role -> harness-assigned session ID, filled in after each role's first call
        self.sessions: dict[str, str] = {}

    # helpers

    def fmt(self, template: str) -> str:
        return PREAMBLE.format(branch=self.branch) + "\n" + template.format(
            plan=self.plan_rel, critique=self.critique_rel, notes=self.notes_rel
        )

    def git(self, *argv: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *argv], cwd=cwd or self.repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    def agent(self, phase: str, spec: Spec, template: str, role: str | None = None) -> None:
        """Run one step. Steps sharing a `role` continue the same session."""
        self.step += 1
        prompt = self.fmt(template)
        session = self.sessions.get(role) if role else None
        if self.args.dry_run and role and role in self.sessions:
            session = f"<{role} session>"
        cmd = TOOLS[spec.harness](prompt, spec.model, session, self.args.yolo)
        label = f"[{self.step:02d}] {phase:<10} {spec}"
        if self.args.dry_run:
            shown = [f"<{phase} prompt>" if a is prompt else a for a in cmd]
            print(f"{label}\n     {shlex.join(shown)}")
            if role:
                self.sessions[role] = "dry-run"
            return
        stem = self.logs / f"{self.step:02d}-{phase}"
        log = stem.with_suffix(".log")
        stem.with_suffix(".cmd").write_text(shlex.join(cmd) + "\n")
        print(f"{label} ... ", end="", flush=True)
        started = time.monotonic()
        with log.open("w") as fh:
            result = subprocess.run(
                cmd, cwd=self.worktree, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT
            )
        print(f"{'done' if result.returncode == 0 else 'FAILED'} ({(time.monotonic() - started) / 60:.1f}m)")
        if result.returncode != 0:
            raise PipelineError(f"{phase} exited {result.returncode}; see {log}")
        if role and role not in self.sessions:
            match = SESSION_ID_RE.search(log.read_text())
            if not match:
                raise PipelineError(f"{phase}: no session ID found in {log}")
            self.sessions[role] = match.group(1)

    # phases

    def preflight(self) -> None:
        for name in ("plan", "critique", "implement"):
            spec: Spec = getattr(self.args, name)
            if not shutil.which(spec.harness):
                raise PipelineError(f"--{name}: {spec.harness!r} not found on PATH")
        try:
            self.git("rev-parse", "--verify", "--quiet", f"{self.args.base}^{{commit}}")
        except subprocess.CalledProcessError:
            raise PipelineError(f"base {self.args.base!r} is not a commit")
        if self.git("status", "--porcelain"):
            print(f"note: uncommitted changes here are not included; worktree is cut from {self.args.base}")

    def create_worktree(self) -> None:
        print(f"worktree   {self.worktree}\nbranch     {self.branch} (from {self.args.base})")
        if self.args.dry_run:
            return
        self.git("worktree", "add", "-b", self.branch, str(self.worktree), self.args.base)
        self.logs.mkdir(parents=True)
        (self.art / ".gitignore").write_text("*\n")

    def setup(self) -> None:
        if not self.args.setup:
            return
        print(f"setup      {self.args.setup}")
        if self.args.dry_run:
            return
        log = self.logs / "00-setup.log"
        with log.open("w") as fh:
            result = subprocess.run(
                self.args.setup, shell=True, cwd=self.worktree, stdin=subprocess.DEVNULL,
                stdout=fh, stderr=subprocess.STDOUT, env={**os.environ, "SOURCE_REPO": str(self.repo)},
            )
        if result.returncode != 0:
            raise PipelineError(f"setup exited {result.returncode}; see {log}")

    def plan(self) -> None:
        self.agent("plan", self.args.plan, PLAN_PROMPT, role="planner")
        if not self.args.dry_run and not (self.worktree / self.plan_rel).is_file():
            raise PipelineError(f"planner did not write {self.plan_rel}")

    def critique_loop(self) -> None:
        critique = self.worktree / self.critique_rel
        for rnd in range(1, self.args.rounds + 1):
            before = critique.stat().st_mtime if critique.exists() else None
            self.agent(
                f"critique-{rnd}", self.args.critique,
                CRITIQUE_PROMPT if rnd == 1 else RECRITIQUE_PROMPT,
                role="critic",
            )
            if self.args.dry_run:
                verdict = "REVISE"
            else:
                if not critique.exists() or critique.stat().st_mtime == before:
                    raise PipelineError(f"critic did not write/update {self.critique_rel} in round {rnd}")
                shutil.copy(critique, self.art / f"critique-{self.run_id}-round-{rnd}.md")
                verdict = parse_verdict(critique.read_text())
                if verdict is None:
                    print("     no VERDICT line found; treating as REVISE")
                    verdict = "missing -> treated as REVISE"
                else:
                    print(f"     verdict: {verdict}")
            self.verdicts.append(verdict)
            if verdict == "NO_MAJOR_ISSUES":
                return
            self.agent(f"revise-{rnd}", self.args.plan, REVISE_PROMPT, role="planner")

    def implement(self) -> None:
        self.agent("implement", self.args.implement, IMPLEMENT_PROMPT)

    def summary(self) -> None:
        if self.args.dry_run:
            return
        commits = self.git("log", "--oneline", f"{self.args.base}..{self.branch}")
        dirty = self.git("status", "--porcelain", cwd=self.worktree)
        print("\n=== auto-improve finished ===")
        print(f"branch     {self.branch}")
        print(f"worktree   {self.worktree}")
        print(f"artifacts  {self.art}")
        for i, v in enumerate(self.verdicts, 1):
            print(f"round {i}    {v}")
        print(f"\ncommits ({len(commits.splitlines())}):\n{commits or '  (none)'}")
        if dirty:
            print(f"\nwarning: worktree has uncommitted changes:\n{dirty}")

    def execute(self) -> None:
        self.preflight()
        self.create_worktree()
        self.setup()
        self.plan()
        self.critique_loop()
        self.implement()
        self.summary()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    for name in ("plan", "critique", "implement"):
        parser.add_argument(
            f"--{name}", required=True, type=parse_spec, metavar="HARNESS[:MODEL]",
            help=f"harness and model for the {name} phase ({'/'.join(TOOLS)}); model passed verbatim",
        )
    parser.add_argument("--rounds", type=int, default=2, help="max critique/revise cycles (default 2)")
    parser.add_argument("--base", default="main", help="branch to cut the worktree from (default main)")
    parser.add_argument("--setup", help="shell command run in the worktree first; $SOURCE_REPO is the original checkout")
    parser.add_argument("--yolo", action="store_true", help="bypass all harness permission checks")
    parser.add_argument("--dry-run", action="store_true", help="print the commands without running anything")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")

    try:
        repo = Path(
            subprocess.run(
                ["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True
            ).stdout.strip()
        )
    except subprocess.CalledProcessError:
        parser.error("must be run inside a git repository")

    try:
        Run(args, repo).execute()
    except PipelineError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
