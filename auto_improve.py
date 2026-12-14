#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Unattended improvement pipeline: plan -> critique <-> revise -> implement.

Each phase runs a terminal agent harness headlessly, chosen per phase as
`harness[:model]`. The model string is passed verbatim to the harness's own
--model flag. All work happens in a fresh git worktree (under
~/.auto-improve/worktrees by default) on a new branch `auto-improve/<run id>`. Working files (plan, critiques, logs) live in the
self-ignored `.auto-improve/<run id>/` inside it. On success the plan and
final critique are committed there as a last commit and the worktree is
removed, leaving just the branch. A failed run keeps its worktree for
inspection (remove it with --cleanup).

Run it from inside the git repository you want to improve.

Example:
    auto-improve --plan claude:opus --critique opencode:openai/gpt-5 \\
        --implement claude:sonnet --rounds 2 \\
        --setup 'cp "$SOURCE_REPO/.env" .env && make setup'

Steer a run toward one area with --focus (inline text, or @FILE):
    auto-improve ... --focus 'Improve readability; ignore ${PROJECT_ROOT}/tests'

Each run prints a short run ID. From another terminal in the same repo:
    auto-improve --watch RUN_ID     # follow a run's progress live
    auto-improve --cleanup RUN_ID   # remove its worktree and branch
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import tomllib
import uuid
from collections.abc import Callable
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
Examine this project. Identify areas of improvement, then rank them by value
(benefit against cost and risk). Write at most the top {max_improvements} as a plan to
{plan}: one numbered section per improvement, in priority order, each with
its rationale, the files it touches, and how to verify it. List any others
you considered, one line each, under a final unnumbered "Deferred" heading;
they won't be implemented. Do not change any other files.
"""

CRITIQUE_PROMPT = """\
{plan} contains a plan of improvements for this project. Critique it against
the actual codebase: wrong assumptions, risky or low-value items, missing
steps, ordering problems, better alternatives. The plan may hold at most
{max_improvements} numbered improvements, with the rest listed as deferred: where a
deferred item is worth more than a numbered one, say which to swap. Write the
critique to {critique}. Do not change any other files.

End the critique with exactly one final line, either
`VERDICT: REVISE` or `VERDICT: NO_MAJOR_ISSUES`.
"""

RECRITIQUE_PROMPT = """\
{plan} has been revised in response to your critique. Re-examine it against
the codebase, then write your updated critique to {critique}, replacing its
contents. Only that file is read, not your reply. Do not change any other
files.

End the critique with exactly one final line, either
`VERDICT: REVISE` or `VERDICT: NO_MAJOR_ISSUES`.
"""

REVISE_PROMPT = """\
{critique} contains a critique of the plan in {plan}. Incorporate that
feedback into {plan}. Keep at most {max_improvements} numbered improvements: if
the feedback adds or promotes one, move a lower-priority item to "Deferred".
Where you deliberately don't take a point, record it and why in a "Rejected
feedback" section at the end of the plan. Do not change any other files.
"""

# Resumes the session of a plan, critique or revise step whose file is missing
# or unchanged. Filled in with {target} before the usual fmt() fields.
RETRY_PROMPT = """\
Your last step was meant to write {target}, but that file is missing or
unchanged. Only that file is read: anything you put in your reply is
discarded. Do the work the last step asked for and write the result to
{target} now, using your file-writing tool. Do not change any other files.
"""

IMPLEMENT_PROMPT = """\
{plan} contains a plan for a number of improvements to this project.
Implement its numbered improvements; skip anything listed under "Deferred".

- Make each improvement a separate, isolated commit with a clear message.
- Run the project's tests (see its CLAUDE.md / README) before each commit.
- Where items are independent, parallelize with subagents if you can, but
  make all commits yourself so they stay separate and in order.
- Never commit anything under .auto-improve/.
- If an item can't be made to work with passing tests, drop it and explain
  why in {notes}.
- Leave the working tree clean when you finish.
"""

# Appended (when --focus is given) to the plan prompt and the first critique
# prompt. Later revise/re-critique calls resume sessions that already have it.
FOCUS_PLAN = """\
The user has given the following guidance for this plan. Use it to direct
and scope which improvements you identify:

<guidance>
{guidance}
</guidance>
"""

FOCUS_CRITIQUE = """\
The plan's author was given the following guidance by the user. Judge the
plan against it: flag where the plan drifts away from it or misses what it
asks for, and don't mark the plan down for leaving out areas the guidance
excludes:

<guidance>
{guidance}
</guidance>
"""


# --- Focus guidance ---------------------------------------------------------
# Placeholders usable in --focus guidance, written ${NAME}. Adding one is one
# entry here: expansion, validation and --help all read from this table.

PLACEHOLDERS: dict[str, tuple[str, Callable[[Run], str]]] = {
    "PROJECT_ROOT": ("root of the run's worktree (where the agents work)", lambda r: str(r.worktree)),
    "RUN_ID": ("this run's ID", lambda r: r.run_id),
    "BRANCH": ("this run's branch, auto-improve/<run id>", lambda r: r.branch),
    "BASE": ("branch the run starts from (--base, default main)", lambda r: r.args.base),
}

PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
GUIDANCE_TAGS = ("<guidance>", "</guidance>")


def read_focus(value: str) -> str:
    """Guidance text from --focus: inline text, or @path to read it from a file."""
    if value.startswith("@"):
        path = Path(value[1:]).expanduser()
        try:
            text = path.read_text()
        except OSError as exc:
            raise PipelineError(f"--focus: can't read {path}: {exc.strerror}")
    else:
        text = value
    text = text.strip()
    if not text:
        raise PipelineError("--focus: guidance is empty")
    for tag in GUIDANCE_TAGS:
        if tag in text:
            raise PipelineError(f"--focus: guidance may not contain {tag}")
    return text


def expand_placeholders(text: str, run: Run) -> str:
    unknown = sorted({name for name in PLACEHOLDER_RE.findall(text) if name not in PLACEHOLDERS})
    if unknown:
        raise PipelineError(
            f"--focus: unknown placeholder {', '.join('${' + n + '}' for n in unknown)}; "
            f"valid: {', '.join('${' + n + '}' for n in PLACEHOLDERS)}"
        )
    return PLACEHOLDER_RE.sub(lambda m: PLACEHOLDERS[m.group(1)][1](run), text)


def placeholder_help() -> str:
    names = {name: "${" + name + "}" for name in PLACEHOLDERS}
    width = max(map(len, names.values()))
    lines = ["placeholders for --focus (only the ${NAME} form is expanded):"]
    lines += [f"  {names[n]:<{width}}  {desc}" for n, (desc, _) in PLACEHOLDERS.items()]
    lines.append("\nQuote inline guidance with single quotes so your shell leaves ${...} alone.")
    return "\n".join(lines)


# --- Pipeline ---------------------------------------------------------------

VERDICT_RE = re.compile(r"VERDICT:\W*(REVISE|NO_MAJOR_ISSUES)\b", re.IGNORECASE)


def parse_verdict(text: str) -> str | None:
    """Last VERDICT in the text, upper-cased, or None if there isn't one."""
    matches = VERDICT_RE.findall(text)
    return matches[-1].upper() if matches else None


def fingerprint(path: Path) -> tuple[int, int, bytes] | None:
    """(mtime_ns, size, sha1) of a file, or None if it's missing. Content catches coarse mtimes."""
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, hashlib.sha1(path.read_bytes()).digest()
    except FileNotFoundError:
        return None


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


def kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL a child started with start_new_session=True, with everything it spawned."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


@dataclass
class Run:
    args: argparse.Namespace
    repo: Path
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    step: int = 0
    verdicts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.branch = f"auto-improve/{self.run_id}"
        worktree_dir = self.repo / Path(self.args.worktree_dir).expanduser()
        self.worktree = worktree_dir.resolve() / f"{self.repo.name}-{self.run_id}"
        self.art_rel = Path(".auto-improve") / self.run_id
        self.art = self.worktree / self.art_rel
        self.logs = self.art / "logs"
        self.plan_rel = self.art_rel / f"improvements-{self.run_id}.md"
        self.critique_rel = self.art_rel / f"critique-{self.run_id}.md"
        self.notes_rel = self.art_rel / f"implementation-notes-{self.run_id}.md"
        # role -> harness-assigned session ID, filled in after each role's first call
        self.sessions: dict[str, str] = {}
        self.focus = expand_placeholders(read_focus(self.args.focus), self) if self.args.focus else None

    # helpers

    def fmt(self, template: str, extra: str = "") -> str:
        prompt = PREAMBLE.format(branch=self.branch) + "\n" + template.format(
            plan=self.plan_rel, critique=self.critique_rel, notes=self.notes_rel,
            max_improvements=self.args.max_improvements,
        )
        return prompt + "\n" + extra if extra else prompt

    def focus_block(self, template: str) -> str:
        return template.format(guidance=self.focus) if self.focus else ""

    def git(self, *argv: str, cwd: Path | None = None) -> str:
        return git(*argv, cwd=cwd or self.repo)

    def agent(self, phase: str, spec: Spec, template: str, role: str | None = None,
              extra: str = "") -> None:
        """Run one step. Steps sharing a `role` continue the same session."""
        self.step += 1
        prompt = self.fmt(template, extra)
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
        returncode = self.run_logged(phase, cmd, log)
        print(f"{'done' if returncode == 0 else 'FAILED'} ({(time.monotonic() - started) / 60:.1f}m)")
        if returncode != 0:
            raise PipelineError(f"{phase} exited {returncode}; see {log}")
        if role and role not in self.sessions:
            match = SESSION_ID_RE.search(log.read_text())
            if not match:
                raise PipelineError(f"{phase}: no session ID found in {log}")
            self.sessions[role] = match.group(1)

    def agent_writing(self, target_rel: Path, phase: str, spec: Spec, template: str, role: str,
                      extra: str = "") -> bool:
        """Run a step that must write target_rel, resuming its session once to ask again if it
        doesn't. Return whether the file ended up written or changed."""
        target = self.worktree / target_rel
        before = fingerprint(target)
        self.agent(phase, spec, template, role=role, extra=extra)
        if self.args.dry_run or fingerprint(target) not in (None, before):
            return True
        print(f"     {target_rel} missing or unchanged; asking again")
        self.agent(f"{phase}-retry", spec, RETRY_PROMPT.format(target=target_rel), role=role)
        return fingerprint(target) not in (None, before)

    def run_logged(self, phase: str, cmd: list[str] | str, log: Path, **kwargs: object) -> int:
        """Run cmd in the worktree with output to log, within --step-timeout; return its exit code."""
        minutes = self.args.step_timeout
        with log.open("w") as fh:
            # Own process group, so a timeout or Ctrl-C can kill the harness's children too:
            # killing only the direct child could leave them running.
            proc = subprocess.Popen(cmd, cwd=self.worktree, stdin=subprocess.DEVNULL, stdout=fh,
                                    stderr=subprocess.STDOUT, start_new_session=True, **kwargs)
            try:
                return proc.wait(timeout=minutes * 60 if minutes else None)
            except subprocess.TimeoutExpired:
                kill_group(proc)
                raise PipelineError(f"{phase} timed out after {minutes:g}m; see {log}")
            except KeyboardInterrupt:  # Ctrl-C no longer reaches the new session by itself
                kill_group(proc)
                raise

    # phases

    def preflight(self) -> None:
        for name in ("plan", "critique", "implement"):
            spec: Spec = getattr(self.args, name)
            if not shutil.which(spec.harness):
                raise PipelineError(f"--{name}: {spec.harness!r} not found on PATH")
        try:
            self.git("rev-parse", "--verify", "--quiet", f"{self.args.base}^{{commit}}")
        except PipelineError:
            raise PipelineError(f"base {self.args.base!r} is not a commit")
        if self.git("status", "--porcelain"):
            print(f"note: uncommitted changes here are not included; worktree is cut from {self.args.base}")

    def create_worktree(self) -> None:
        print(f"run id     {self.run_id}   (watch: {sys.argv[0]} --watch {self.run_id})")
        print(f"worktree   {self.worktree}\nbranch     {self.branch} (from {self.args.base})")
        if self.focus:
            print(f"focus      {clip(self.focus, 100)}")
        if getattr(self.args, "config", None):
            print(f"config     {self.args.config}")
        if self.args.dry_run:
            return
        self.worktree.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-b", self.branch, str(self.worktree), self.args.base)
        self.logs.mkdir(parents=True)
        (self.art.parent / ".gitignore").write_text("*\n")
        self.set_status(f"running pid={os.getpid()}")

    def set_status(self, status: str) -> None:
        if not self.args.dry_run and self.art.is_dir():
            (self.art / "status").write_text(status + "\n")

    def setup(self) -> None:
        if not self.args.setup:
            return
        print(f"setup      {self.args.setup}")
        if self.args.dry_run:
            return
        log = self.logs / "00-setup.log"
        returncode = self.run_logged("setup", self.args.setup, log, shell=True,
                                     env={**os.environ, "SOURCE_REPO": str(self.repo)})
        if returncode != 0:
            raise PipelineError(f"setup exited {returncode}; see {log}")

    def plan(self) -> None:
        if not self.agent_writing(self.plan_rel, "plan", self.args.plan, PLAN_PROMPT, "planner",
                                  extra=self.focus_block(FOCUS_PLAN)):
            raise PipelineError(f"planner did not write {self.plan_rel}, even when asked again")

    def critique_loop(self) -> None:
        critique = self.worktree / self.critique_rel
        for rnd in range(1, self.args.rounds + 1):
            if not self.agent_writing(
                self.critique_rel, f"critique-{rnd}", self.args.critique,
                CRITIQUE_PROMPT if rnd == 1 else RECRITIQUE_PROMPT,
                "critic",
                extra=self.focus_block(FOCUS_CRITIQUE) if rnd == 1 else "",
            ):
                raise PipelineError(f"critic did not write/update {self.critique_rel} in round {rnd}, "
                                    "even when asked again")
            if self.args.dry_run:
                verdict = "REVISE"
            else:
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
            if not self.agent_writing(self.plan_rel, f"revise-{rnd}", self.args.plan, REVISE_PROMPT,
                                      "planner"):
                raise PipelineError(f"planner did not update {self.plan_rel} in revise round {rnd}, "
                                    "even when asked again")

    def implement(self) -> None:
        if not self.args.dry_run:
            self.pre_implement = self.git("rev-parse", "HEAD", cwd=self.worktree)
        self.agent("implement", self.args.implement, IMPLEMENT_PROMPT)

    def finish(self) -> None:
        """Commit the plan and final critique, then remove the worktree, leaving only the branch.

        The worktree is kept if the implementer left uncommitted changes, so nothing is lost.
        """
        if self.args.dry_run:
            print(f"finish     commit plan + final critique; remove worktree, keep branch {self.branch}")
            return
        try:
            actual = self.git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=self.worktree)
        except PipelineError:
            actual = None
        if actual != self.branch:
            raise PipelineError(f"implementer left the worktree on {actual or 'a detached HEAD'}, "
                                f"not {self.branch}; worktree kept")
        self.committed = [p for p in (self.plan_rel, self.critique_rel, self.notes_rel)
                          if (self.worktree / p).is_file()]
        self.implemented = int(self.git("rev-list", "--count", f"{self.pre_implement}..HEAD",
                                        cwd=self.worktree))
        # -f: .auto-improve/ ignores itself (subfolders included) so the implementer can't commit it by accident
        self.git("add", "-f", "--", *map(str, self.committed), cwd=self.worktree)
        message = f"Add auto-improve plan and critique (run {self.run_id})"
        if self.focus:
            message += f"\n\nFocus:\n{self.focus}"
        # pathspec: commit only these files, never anything the implementer left staged
        self.git("commit", "-q", "-m", message, "--", *map(str, self.committed), cwd=self.worktree)
        self.dirty = self.git("status", "--porcelain", cwd=self.worktree)
        self.set_status("done")  # before removal, so --watch sees it
        if not self.dirty:
            # --force only because of ignored build output (.env, venv...); tree is clean
            self.git("worktree", "remove", "--force", str(self.worktree))

    def summary(self) -> None:
        if self.args.dry_run:
            return
        commits = self.git("log", "--oneline", f"{self.args.base}..{self.branch}")
        print("\n=== auto-improve finished ===")
        print(f"branch     {self.branch}   (git switch {self.branch})")
        if self.focus:
            print(f"focus      {clip(self.focus, 100)}")
        for i, v in enumerate(self.verdicts, 1):
            print(f"round {i}    {v}")
        print("committed  " + "\n           ".join(map(str, self.committed)))
        print(f"\ncommits ({len(commits.splitlines())}):\n{commits or '  (none)'}")
        if not self.implemented:
            # A warning, not a failure: dropping every item (and saying why) is legitimate.
            if self.notes_rel in self.committed:
                print(f"\nwarning: the implementer made no commits; see {self.notes_rel} on {self.branch}")
            elif self.dirty:
                print(f"\nwarning: the implementer made no commits and wrote no notes; see {self.logs}")
            else:
                print("\nwarning: the implementer made no commits and wrote no notes "
                      "(its log was removed with the worktree)")
        if self.dirty:
            print(f"\nwarning: implementer left uncommitted changes, so the worktree was kept:\n"
                  f"  {self.worktree}\n{self.dirty}")

    def execute(self) -> None:
        self.preflight()
        self.create_worktree()
        try:
            self.setup()
            self.plan()
            self.critique_loop()
            self.implement()
            self.finish()
        except PipelineError as exc:
            self.set_status(f"failed: {exc}")
            raise
        except KeyboardInterrupt:
            self.set_status("interrupted")
            raise
        except Exception as exc:  # a bug: record it, but keep the traceback
            self.set_status(f"failed: unexpected {type(exc).__name__}: {exc}")
            raise
        self.summary()


# --- Watch & cleanup --------------------------------------------------------


def git(*argv: str, cwd: Path | None = None) -> str:
    """Run git and return its stdout; a failure raises PipelineError with git's stderr."""
    try:
        return subprocess.run(
            ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise PipelineError(f"git {' '.join(argv)} failed: {exc.stderr.strip()}")


def find_worktree(run_id: str) -> Path | None:
    """Worktree checked out on auto-improve/<run_id>, if any."""
    path = None
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line == f"branch refs/heads/auto-improve/{run_id}":
            return path
    return None


def run_status(art: Path) -> str:
    """'running', 'stale' (process gone without finishing), a final status, or ''."""
    status_file = art / "status"
    if not status_file.exists():
        return ""
    status = status_file.read_text().strip()
    if status.startswith("running pid="):
        try:
            os.kill(int(status.removeprefix("running pid=")), 0)
        except (ProcessLookupError, ValueError):
            return "stale"
        except PermissionError:
            pass
        return "running"
    return status


def clip(text: str, limit: int = 200) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def brief(tool_input: object) -> str:
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "path", "pattern", "description", "url", "prompt"):
            if tool_input.get(key):
                return clip(str(tool_input[key]), 120)
    return ""


def format_event(line: str) -> list[str]:
    """Readable lines for one log line (claude stream-json, opencode json, or plain text)."""
    if not line.strip():
        return []
    try:
        ev = json.loads(line)
    except ValueError:
        return [f"    {clip(line)}"]
    if not isinstance(ev, dict):
        return []
    kind = ev.get("type")
    # claude
    if kind == "assistant":
        indent = "      " if ev.get("parent_tool_use_id") else "  "  # subagent activity nested
        out = []
        for item in ev.get("message", {}).get("content", []):
            if item.get("type") == "tool_use":
                out.append(f"{indent}→ {item.get('name')} {brief(item.get('input'))}")
            elif item.get("type") == "text" and item.get("text", "").strip():
                out.append(f"{indent}{clip(item['text'])}")
        return out
    if kind == "result":
        mins = ev.get("duration_ms", 0) / 60000
        cost = ev.get("total_cost_usd")
        tail = f"{mins:.1f}m" + (f", ${cost:.2f}" if cost is not None else "")
        if ev.get("is_error"):
            return [f"  ✗ {ev.get('subtype')} ({tail}): {clip(str(ev.get('result', '')))}"]
        return [f"  ✓ finished ({tail})"]
    # opencode
    part = ev.get("part") or {}
    if kind == "tool_use":
        return [f"  → {part.get('tool')} {brief((part.get('state') or {}).get('input'))}"]
    if kind == "text" and part.get("text", "").strip():
        return [f"  {clip(part['text'])}"]
    if kind == "error" or "error" in ev:
        return [f"  ✗ {clip(json.dumps(ev.get('error', ev)))}"]
    return []


def step_header(log: Path) -> str:
    cmd_file = log.with_suffix(".cmd")
    harness = ""
    if cmd_file.exists():
        argv = shlex.split(cmd_file.read_text())
        harness = Path(argv[0]).name
        if "--model" in argv:
            harness += f":{argv[argv.index('--model') + 1]}"
    step, _, phase = log.stem.partition("-")
    return f"\n[{step}] {phase} {harness}".rstrip()


def file_notice(md: Path) -> str:
    text = md.read_text(errors="replace")
    notice = f"  ◆ {md.name} written ({len(text.splitlines())} lines) {md}"
    if md.name.startswith("critique-"):
        notice += f"\n  ◆ verdict: {parse_verdict(text) or 'none yet'}"
    return notice


def watch(run_id: str, poll: float = 1.0) -> None:
    worktree = find_worktree(run_id)
    branch = f"auto-improve/{run_id}"
    if worktree is None:
        if branch_exists(branch):
            raise PipelineError(f"run {run_id} has finished and its worktree was removed; "
                                f"results are on branch {branch}")
        raise PipelineError(f"no worktree found for run {run_id}")
    art = worktree / ".auto-improve" / run_id
    print(f"watching run {run_id} in {worktree} (Ctrl-C to stop watching; the run continues)")
    offsets: dict[Path, int] = {}
    partial: dict[Path, bytes] = {}
    mtimes: dict[Path, float] = {}
    while True:
        if not worktree.exists():  # a finished run removes its worktree
            flush_partials(partial)
            print(f"\n== run done; results are on branch {branch}")
            return
        try:
            status = watch_once(art, offsets, partial, mtimes)
        except FileNotFoundError:  # worktree removed mid-read; the check above reports it
            continue
        if status not in ("", "running"):
            flush_partials(partial)
            print(f"\n== run {status}")
            return
        sys.stdout.flush()
        time.sleep(poll)


def flush_partials(partial: dict[Path, bytes]) -> None:
    """Print each log's last line when it had no trailing newline (e.g. a plain-text error)."""
    for log, data in partial.items():
        if data:
            for out in format_event(data.decode(errors="replace")):
                print(out)
    partial.clear()


def watch_once(art: Path, offsets: dict[Path, int], partial: dict[Path, bytes],
               mtimes: dict[Path, float]) -> str:
    """Print anything new in the run's logs and files; return the status read beforehand."""
    status = run_status(art)  # read before draining, so nothing written after is missed
    for log in sorted((art / "logs").glob("*.log")):
        if log not in offsets:
            offsets[log] = 0
            print(step_header(log))
        with log.open("rb") as fh:
            fh.seek(offsets[log])
            data = fh.read()
        if data:
            offsets[log] += len(data)
            *lines, partial[log] = (partial.get(log, b"") + data).split(b"\n")
            for line in lines:
                for out in format_event(line.decode(errors="replace")):
                    print(out)
    for md in sorted(art.glob("*.md")):
        if "-round-" in md.name:  # snapshots duplicate critique-<id>.md
            continue
        mtime = md.stat().st_mtime
        if mtimes.get(md) != mtime:
            mtimes[md] = mtime
            print(file_notice(md))
    return status


def branch_exists(branch: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                          capture_output=True).returncode == 0


def cleanup(run_id: str) -> None:
    branch = f"auto-improve/{run_id}"
    worktree = find_worktree(run_id)
    if worktree and run_status(worktree / ".auto-improve" / run_id) == "running":
        raise PipelineError(f"run {run_id} is still running; stop it first")
    removed = False
    if worktree:
        git("worktree", "remove", "--force", str(worktree))
        print(f"removed worktree {worktree}")
        removed = True
    else:
        git("worktree", "prune")
    if branch_exists(branch):
        git("branch", "-D", branch)
        print(f"deleted branch {branch}")
        removed = True
    if not removed:
        raise PipelineError(f"nothing found for run {run_id}")


# --- Config file --------------------------------------------------------------
# Per-project defaults: flags > auto-improve.toml > built-in defaults. Keys are the
# long flag names without "--"; the set comes from the parser, minus CONFIG_EXCLUDED.

CONFIG_FILE = "auto-improve.toml"
# yolo: bypassing permissions must be chosen each time, never inherited from a repo.
# The rest are per-invocation actions, not project settings.
CONFIG_EXCLUDED = {"yolo", "dry-run", "watch", "cleanup", "generate-config", "help"}
CONFIG_EXAMPLES = {
    "plan": "claude:opus", "critique": "opencode:openai/gpt-5", "implement": "claude:sonnet",
    "step-timeout": 30, "setup": 'cp "$SOURCE_REPO/.env" .env && make setup',
    "focus": "Improve readability; ignore ${PROJECT_ROOT}/tests",
}


def config_actions(parser: argparse.ArgumentParser) -> dict[str, argparse.Action]:
    """Long option name (no dashes) -> action, for every option the config file may set."""
    return {
        opt[2:]: action
        for action in parser._actions
        for opt in action.option_strings
        if opt.startswith("--") and opt[2:] not in CONFIG_EXCLUDED
    }


def load_config(repo: Path) -> argparse.Namespace | None:
    """The repo's auto-improve.toml parsed as if its keys were flags, or None if there isn't one."""
    path = repo / CONFIG_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise PipelineError(f"{CONFIG_FILE}: {exc}")

    def error(message: str):
        raise PipelineError(f"{CONFIG_FILE}: {message}")

    parser = build_parser()
    parser.error = error
    keys = config_actions(parser)
    unknown = sorted(set(data) - set(keys))
    if unknown:
        error(f"unknown key {', '.join(unknown)}; valid: {', '.join(keys)}")
    argv = []
    for key, value in data.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            error(f"{key} must be a string or number")
        value = str(value)
        if key == "focus" and value.startswith("@"):
            value = "@" + str(repo / Path(value[1:]).expanduser())
        argv.append(f"--{key}={value}")  # "=" so a value starting with "-" isn't read as a flag
    args = parser.parse_args(argv)
    check_args(args, error)
    args.config = path
    return args


def toml_value(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return json.dumps(str(value))  # a JSON string is a valid TOML basic string


def generate_config(parser: argparse.ArgumentParser, args: argparse.Namespace, repo: Path) -> None:
    path = repo / CONFIG_FILE
    if path.exists():
        raise PipelineError(f"{path} already exists; remove it first")
    blocks = [f"# auto-improve settings for this project. Command-line flags override these.\n"
              f"# Not settable here: {', '.join('--' + k for k in sorted(CONFIG_EXCLUDED - {'help'}))}."]
    for key, action in config_actions(parser).items():
        value = getattr(args, action.dest)
        help_text = textwrap.fill(action.help or "", 98, initial_indent="# ", subsequent_indent="# ")
        if value is None:
            line = f"# {key} = {toml_value(CONFIG_EXAMPLES.get(key, ''))}"
        else:
            line = f"{key} = {toml_value(value)}"
        blocks.append(f"{help_text}\n{line}")
    path.write_text("\n\n".join(blocks) + "\n")
    print(f"wrote {path}")


# --- CLI ----------------------------------------------------------------------


DEFAULT_WORKTREE_DIR = "~/.auto-improve/worktrees"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, epilog=placeholder_help(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    for name in ("plan", "critique", "implement"):
        parser.add_argument(
            f"--{name}", type=parse_spec, metavar="HARNESS[:MODEL]",
            help=f"harness and model for the {name} phase ({'/'.join(TOOLS)}); model passed verbatim",
        )
    other = parser.add_mutually_exclusive_group()
    other.add_argument("--watch", metavar="RUN_ID", help="follow a run's progress from another terminal")
    other.add_argument("--cleanup", metavar="RUN_ID", help="remove a run's worktree and branch")
    other.add_argument("--generate-config", action="store_true",
                       help=f"write a starter {CONFIG_FILE} at the repo root, holding the defaults "
                            f"and any other flags given")
    parser.add_argument("--rounds", type=int, default=2, help="max critique/revise cycles (default 2)")
    parser.add_argument("--max-improvements", type=int, default=5, metavar="N",
                        help="most improvements the plan may include; the planner ranks what it "
                             "finds and defers the rest (default 5)")
    parser.add_argument("--step-timeout", type=float, metavar="MINUTES",
                        help="fail the run if --setup or any agent step takes longer (default: no limit)")
    parser.add_argument("--base", default="main", help="branch to cut the worktree from (default main)")
    parser.add_argument("--worktree-dir", default=DEFAULT_WORKTREE_DIR, metavar="DIR",
                        help="where run worktrees go, as DIR/<repo>-<run id>; a relative DIR is "
                             f"relative to the repo root (default {DEFAULT_WORKTREE_DIR})")
    parser.add_argument(
        "--focus", metavar="TEXT|@FILE",
        help="steer the plan: guidance added to the plan and first critique prompts (it doesn't "
             "replace them). Give the text inline, or @FILE to read it from a file. May use the "
             "${NAME} placeholders listed below; relative paths such as tests/ are relative to "
             "the project root. May not contain <guidance> or </guidance>.",
    )
    parser.add_argument("--setup", help="shell command run in the worktree first; $SOURCE_REPO is the original checkout")
    parser.add_argument("--yolo", action="store_true", help="bypass all harness permission checks")
    parser.add_argument("--dry-run", action="store_true", help="print the commands without running anything")
    return parser


def check_args(args: argparse.Namespace, error: Callable[[str], object]) -> None:
    if args.rounds < 1:
        error("--rounds must be at least 1")
    if args.max_improvements < 1:
        error("--max-improvements must be at least 1")
    if args.step_timeout is not None and args.step_timeout <= 0:
        error("--step-timeout must be greater than 0")


def main() -> int:
    parser = build_parser()
    try:
        repo = Path(git("rev-parse", "--show-toplevel"))
    except PipelineError:
        repo = None
    try:
        config = load_config(repo) if repo else None
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    args = parser.parse_args(namespace=config)
    check_args(args, parser.error)
    if repo is None:
        parser.error("must be run inside a git repository")

    try:
        if args.watch:
            watch(args.watch)
        elif args.cleanup:
            cleanup(args.cleanup)
        elif args.generate_config:
            generate_config(parser, args, repo)
        else:
            missing = [f"--{n}" for n in ("plan", "critique", "implement") if not getattr(args, n)]
            if missing:
                parser.error(f"required: {', '.join(missing)}")
            Run(args, repo).execute()
    except PipelineError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
