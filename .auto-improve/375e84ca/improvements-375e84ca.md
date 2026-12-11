# auto-improve: improvement plan (run 375e84ca)

Scope: I examined `auto_improve.py`, the tests, the fake agent and every `docs/` page, and checked
each item against `docs/decisions.md`. Nothing below reverses a settled decision. The items are
mostly correctness fixes in the "never silently discard work" and "don't trust exit codes" areas,
then test coverage for behaviour that has none yet. The baseline is 25 tests passing
(`uv run --with pytest python -m pytest`).

General rules for the implementer (from CLAUDE.md):

- One commit per numbered item, in this order. The pipeline commits to the run branch, not `main`.
- Stay in one file and use only the standard library. Don't add an adapter framework or a config file.
- Any behaviour change updates its `docs/` page in the same commit and gets a test that uses the
  fake agent wherever a run is involved.
- Tests: arrange/act/assert, no loops in setup, no comments that restate the test name.
- If you change `tests/e2e/fake_agent.py`, keep its step detection strings
  ("Examine this project", "Critique it", "Re-examine", "Incorporate") as they are, and document
  each new environment variable in its docstring and in `docs/testing.md`.

Several items add environment knobs to the fake agent. To keep them consistent, use these names:

| Variable | Effect |
|---|---|
| `FAKE_FAIL=step` (exists) | exit 1 at that step |
| `FAKE_SKIP=step` (new) | exit 0 at that step **without** doing its work (simulates opencode's silent failures) |
| `FAKE_VERDICT=none` (new) | the critic writes its file with no `VERDICT:` line |
| `FAKE_LEAVE=staged\|switched` (new) | the implementer commits as usual, then either stages an extra uncommitted file, or switches the worktree to a new branch |

Each item adds only the knob it needs.

---

## 1. `finish` must commit only the run's own files

**Problem (confirmed by experiment).** `Run.finish` runs `git add -f -- <plan> <critique> <notes>`
and then `git commit -q -m ...` **without a pathspec**. If the implementer left changes *staged but
uncommitted*, they are swept into the "Add auto-improve plan and critique" commit. Then
`git status --porcelain` reports a clean tree and the worktree is **removed**. The leftover work
ends up hidden inside a commit that claims to hold only the plan, and the "implementer left
uncommitted changes" warning never prints. That breaks the "never silently discard work" rule and
the "one commit per improvement" contract.

I checked this in a scratch repo. With `git commit -m msg -- <paths>`, only the listed paths are
committed (the force-added ignored files included), and a separately staged file stays staged, so
the tree still shows as dirty.

**Change.** In `finish`, pass the same paths to the commit:
`self.git("commit", "-q", "-m", message, "--", *map(str, self.committed), cwd=self.worktree)`.

Scope notes:

- `self.committed` always contains the plan and the critique. The notes file is included only if
  the implementer wrote it, and that's fine.
- This item is only about *staged* leftovers. Unstaged and untracked leftovers already make
  `git status --porcelain` dirty, so the worktree is kept.
- If the implementer edited one of the run's own `.auto-improve/<id>/` files, that edit is
  committed with them. That's intended: the pipeline owns those files, and the implement prompt
  forbids committing them.

**Files.** `auto_improve.py` (`Run.finish`), `tests/e2e/fake_agent.py` (`FAKE_LEAVE=staged`: after
committing NOTES, write `LEFTOVER` and `git add` it), `tests/test_pipeline.py`,
`docs/architecture.md` (finish step 7: say that only those files are committed), `docs/testing.md`.

**Verify.** New test `test_staged_leftovers_are_not_swept_into_the_plan_commit`. With
`FAKE_LEAVE=staged`, the run exits 0. `git show --name-only --format= auto-improve/<id>` lists only
the `.auto-improve/<id>/` files. The worktree directory still exists, and stdout contains
"implementer left uncommitted changes". Run the full suite.

## 2. `finish` must check that the worktree is still on the run's branch

**Problem.** Nothing stops the implementer from running `git switch -c something` or leaving HEAD
detached. `finish` would then commit the plan to that other branch or to a detached HEAD.
`summary` would run `git log base..auto-improve/<id>`, which would miss the implementer's commits,
and the worktree would be removed if clean. The commits would then survive only on a branch the
user doesn't know about, or only in the reflog.

**Change.** At the start of the non-dry-run part of `finish`, read
`git symbolic-ref --quiet --short HEAD` in the worktree. If it fails (detached HEAD) or differs from
`self.branch`, raise
`PipelineError(f"implementer left the worktree on {actual or 'a detached HEAD'}, not {self.branch}; worktree kept")`.
`execute` already records `failed: ...` and keeps the worktree. Don't try to switch back
automatically. Guessing could lose work, and the user can sort it out in the kept worktree.

**Order with item 3:** item 2 lands first, while `Run.git` still raises
`subprocess.CalledProcessError`. `symbolic-ref --quiet` exits non-zero on a detached HEAD, so in
this item catch `subprocess.CalledProcessError` and treat it as detached. Item 3 must change that
`except` to `PipelineError` (it's listed there).

**Files.** `auto_improve.py` (`Run.finish`), `tests/e2e/fake_agent.py`
(`FAKE_LEAVE=switched`: after committing, `git switch -q -c elsewhere`; `FAKE_LEAVE=detached`:
after committing, `git switch -q --detach`), `tests/conftest.py`, `tests/test_pipeline.py`,
`docs/architecture.md` (finish step).

**Verify.** Two new tests:

- `FAKE_LEAVE=switched`: the exit code is 1, the output mentions "not auto-improve/<id>", the
  worktree still exists, and the kept status file starts with `failed: implementer left the
  worktree on elsewhere`.
- `FAKE_LEAVE=detached`: the same checks, with "a detached HEAD" in the message.

`main` prints errors to stderr, but the `cli` fixture consumes `capsys.readouterr()` and returns
only `.out`, so tests can't see errors. In this commit, change `cli` in `tests/conftest.py` to
return `captured.out + captured.err` as its second value, and update its docstring. The relative
order of stdout and stderr is lost, but every existing assertion checks for a substring, so they
all still pass. Items 3–7 rely on this.

## 3. Turn git failures into clean errors, and record a status for every failure

**Problem.** `Run.git` and the module-level `git()` use `check=True`, and only `finish` converts
`CalledProcessError`. Any other git failure produces a Python traceback instead of `error: ...`,
and git's stderr, which says what went wrong, isn't shown. Examples:

- `git worktree add` when the target path already exists.
- `git log` in `summary`.
- `git worktree remove` or `git branch -D` in `--cleanup` (e.g. a locked worktree).
- `git worktree list` in `find_worktree`, which `--watch` and `--cleanup` both use. Wrapping the
  module-level `git()` turns these into clean `error:` messages via `main()` too.

Also, `execute` sets the status file only for `PipelineError` and `KeyboardInterrupt`. Any other
exception leaves `running pid=N`, which `--watch` later reports as the vague `stale`.

**Change.**

- `Run.git` and `git()`: catch `CalledProcessError` and raise
  `PipelineError(f"git {' '.join(argv)} failed: {exc.stderr.strip()}")`.
- Keep the `rev-parse` calls that rely on the exception working. `preflight` catches
  `CalledProcessError` on purpose, so change it to catch `PipelineError`. `main`'s
  "must be run inside a git repository" check needs the same change. So does item 2's branch
  check in `finish`, which currently catches `CalledProcessError`.
- The `try/except CalledProcessError` in `finish` becomes redundant. Remove it, so the message
  comes from one place. Messages change from `finishing failed: ...` to `git ... failed: ...`.
  Nothing in the tests or docs depends on the old prefix; check with
  `grep -rn "finishing failed" .`.
- `execute`: add `except Exception as exc: self.set_status(f"failed: unexpected {type(exc).__name__}: {exc}"); raise`
  after the existing `PipelineError` and `KeyboardInterrupt` handlers. It still re-raises, so real
  bugs keep their traceback; only the status file improves.

**Files.** `auto_improve.py` (`Run.git`, `git`, `preflight`, `finish`, `execute`, `main`),
`tests/test_pipeline.py`, `docs/architecture.md` ("Error handling conventions").

**Verify.** Two new tests:

- `test_worktree_path_collision_is_a_clean_error`:
  - Monkeypatch `ai.uuid.uuid4` to return an object whose `.hex` is a fixed string, e.g.
    `SimpleNamespace(hex="deadbeef" * 4)`.
  - Create a non-empty directory at `repo.parent / "project-auto-improve-deadbeef"`.
  - Call `cli(...)`. The exit code is 1, and the output (stdout plus stderr, after item 2) contains
    `git worktree add` and `already exists`. Keep these substring checks loose, because git's
    wording varies between versions.
- `test_unexpected_error_is_recorded_in_status`:
  - Monkeypatch `ai.Run.implement` to raise `RuntimeError("boom")`.
  - `pytest.raises(RuntimeError)` around `cli(...)`.
  - The kept worktree's status file reads `failed: unexpected RuntimeError: boom`. Take the run ID
    from the single `auto-improve/*` branch, because `cli` doesn't return one when `main` raises.

The existing tests must still pass, especially the cleanup and failed-run ones.

## 4. Check that the revise step actually updated the plan, and detect changes robustly

**Problem.** CLAUDE.md says "Don't trust exit codes alone. Check that a step produced its file."
The plan step and every critique round check their files, but `revise-N` doesn't. A planner that
exits 0 without touching the plan (the opencode failure mode in `docs/harnesses.md`) lets the next
round critique an unchanged plan, and the run carries on as if it had been revised. Separately, the
critique check compares float `st_mtime` values. On filesystems with coarse timestamps, a rewrite
within the same tick looks unchanged, which is a false failure.

**Change.**

- Add a small helper, `def fingerprint(path: Path) -> tuple[int, int, bytes] | None`, returning
  `(st_mtime_ns, st_size, sha1 of contents)`, or None if the file is missing (`hashlib` is
  stdlib). Use it in `critique_loop` for both the critique and the plan.
- The failure condition is `after is None or after == before`. A file that is missing afterwards,
  including one that existed before and was deleted, fails, as does an unchanged one. A plain
  "fingerprints differ" test would wrongly pass a deleted file. This keeps the current critique
  guard's `not critique.exists()` behaviour.
- Take the plan's fingerprint immediately before each `revise-N` call and compare it straight
  after (not in dry-run). On failure, raise
  `PipelineError(f"planner did not update {self.plan_rel} in revise round {rnd}")`.
- `FAKE_SKIP=step` in the fake agent must still print the normal init, tool-use and `result`
  events and exit 0. It skips only the file write or commit. Keep the step-detection strings
  unchanged.
- Since the revise prompt always asks for a "Rejected feedback" section, a revise call that writes
  nothing is a failure, not a legitimate no-op.

**Files.** `auto_improve.py` (`critique_loop`, new helper), `tests/e2e/fake_agent.py`
(`FAKE_SKIP`), `tests/test_pipeline.py`, `docs/architecture.md` (critique loop: the write check
now covers revise and uses content as well as mtime).

**Verify.** New tests:

- `FAKE_SKIP=revise`: exit 1, and the status file says `failed: planner did not update`. Read it
  from the kept worktree's `.auto-improve/<id>/status`.
- `FAKE_SKIP=critique`: exit 1 with "critic did not write/update". This behaviour exists but is
  untested.

The existing `test_critique_loop_stops_on_no_major_issues` must still pass.

## 5. Warn when the implementer made no commits

**Problem.** The implement step has no output check at all. If the implementer exits 0 having done
nothing (a rate-limit error printed as plain text, say), the run reports success. The only clue is
`commits (1)`, the plan commit, buried in the summary. A missing plan file fails the run, but this
case doesn't, even though it's the expensive step.

**Change.** Don't fail the run: the implementer may legitimately drop every item and explain why
in the notes file, and the plan and critique are still worth committing. The docs should state
that this is a deliberate choice.

- In `Run.implement()`, on real runs only, store the worktree's HEAD SHA on `self`
  (`self.pre_implement = self.git("rev-parse", "HEAD", cwd=self.worktree)`) before calling
  `agent`.
- In `finish`, before the plan commit, store `self.implemented = int(git rev-list --count
  <pre_implement>..HEAD)`.
- `summary` prints the warning when that count is 0. The message must point only at things that
  still exist after a successful run, when the worktree and its logs are gone:
  - If the notes file was committed:
    `warning: the implementer made no commits; see <notes_rel> on <branch>`.
  - Otherwise:
    `warning: the implementer made no commits and wrote no notes (its log was removed with the worktree)`.
  - If the worktree was kept because it's dirty, say `see <worktree>/<logs dir>` instead.

  Keep the wording short, and don't suggest `--watch`: it can't replay logs that have been
  removed.

**Files.** `auto_improve.py` (`implement`, `finish`, `summary`), `tests/test_pipeline.py`,
`docs/architecture.md` (implement and summary steps).

**Verify.** New test: with `FAKE_SKIP=implement`, the exit code is 0 and stdout contains
"warning: the implementer made no commits". In the existing
`test_successful_run_leaves_only_a_branch`, that string must not appear (add one assertion).

## 6. `--watch` drops a final line that has no trailing newline

**Problem.** `watch_once` splits each new chunk on `\n` and holds back the trailing fragment in
`partial[log]` until more data arrives. When the run ends, `watch` returns without printing what's
left. Real failures often end that way, e.g. opencode's plain-text `Error: Free usage limit reached`
(see `docs/harnesses.md`), so the most important line of a failed run can be missing from `--watch`.

**Change.** When `watch` sees a final status, it should print every non-empty `partial[log]`
through `format_event` before printing `== run <status>`. Add a tiny helper, e.g.
`flush_partials(partial)`, so the logic stays out of the loop. Call it on both exit paths: the
final-status one, and the "worktree disappeared" one before `== run done`. The second only prints
fragments already read into memory, so it's safe after the files are gone.

**Files.** `auto_improve.py` (`watch`, plus a helper), `tests/e2e/fake_agent.py` (with `FAKE_FAIL`,
also write `Error: fake failure` to stdout with **no** trailing newline before exiting, after the
existing JSON error event). This changes `FAKE_FAIL` for every test that uses it. Only the watch
test reads log contents, so nothing else should be affected.
`tests/test_pipeline.py`, `docs/architecture.md` (watch bullet), `docs/testing.md` (fake agent
behaviour).

**Verify.** Extend `test_failed_run_keeps_worktree_and_watch_replays_it` with
`assert "    Error: fake failure" in watched`. It fails before the change and passes after it.

## 7. Cover existing behaviour that has no tests

**Problem.** Several documented behaviours have no test at all, so a regression would go unnoticed:

- `--dry-run`, which `docs/testing.md` recommends for checking flags.
- `--setup` with `$SOURCE_REPO`, and its failure path.
- A missing verdict counted as REVISE.
- `--rounds` being exhausted.
- `run_status` returning `stale`.
- `--cleanup` refusing a running run.
- `--watch` on a finished run whose worktree is gone.
- `--watch` and `--cleanup` with an unknown run ID.

**Change.** Add tests only; production code doesn't change unless a test exposes a bug. If one
does, fix it in its own commit. All but the last bullet go in `tests/test_pipeline.py`, unrolled
with no loops:

- `test_dry_run_creates_nothing`: run with `--dry-run`, plus the usual `--plan`, `--critique` and
  `--implement` arguments; exit 0; output contains `<plan prompt>`
  and `<planner session>`; `git worktree list` has one line; no `auto-improve/*` branch exists.
- `test_setup_runs_in_worktree_with_source_repo`: `--setup 'echo "$SOURCE_REPO" > from-setup.txt'`
  plus `FAKE_FAIL=plan`, so the worktree is kept. Then `from-setup.txt` in the worktree contains
  `str(repo)`.
- `test_failing_setup_fails_the_run`: `--setup 'exit 3'` gives exit code 1, and the kept status
  file starts with `failed: setup exited 3`.
- `test_missing_verdict_counts_as_revise`: `FAKE_VERDICT=none --rounds 1` gives exit 0, and stdout
  contains `round 1    missing -> treated as REVISE`.
- `test_rounds_limit_stops_the_loop`: `FAKE_VERDICT=none --rounds 2` gives exactly two
  `critique-` steps and two `revise-` steps in stdout, then implement.
- `test_cleanup_refuses_a_running_run`: after a `FAKE_FAIL=plan` run, overwrite its status file
  with `running pid={os.getpid()}`; `--cleanup` exits 1 with "still running", and the worktree
  still exists.
- `test_watch_after_success_points_to_branch`: after a successful run, call `ai.watch(run_id)`
  directly. It raises `PipelineError` matching "results are on branch".
- Two separate tests, one behaviour each:
  - `test_watch_unknown_run`: `cli("--watch", "00000000")` exits 1, and the output contains
    "no worktree found".
  - `test_cleanup_unknown_run`: `cli("--cleanup", "00000000")` exits 1, and the output contains
    "nothing found".
- In `tests/test_units.py`: `test_run_status_stale_for_dead_pid`. Start
  `subprocess.Popen([sys.executable, "-c", ""])`, `wait()` for it, then write
  `running pid=<its pid>` to a status file in `tmp_path`. `run_status` should return `"stale"`.
  Also `test_run_status_running_for_live_pid` using `os.getpid()`.

`FAKE_VERDICT=none` is checked only in the fake agent's critique step. The critic still writes
(or extends) the critique file as usual, so the "critic did not write/update" guard isn't
triggered, but it leaves out the `VERDICT:` line.

**Files.** `tests/test_pipeline.py`, `tests/test_units.py`, `tests/e2e/fake_agent.py`
(`FAKE_VERDICT`), `docs/testing.md` (list of what the pipeline tests cover, and the new fake agent
variables).

**Verify.** The full suite passes and still takes only a few seconds. For a quick sanity check
that the new tests have teeth, temporarily break one behaviour (e.g. make `parse_verdict` always
return `None`), confirm the related test fails, then revert. Don't commit the breakage.

## 8. Fix the corrupted line in CLAUDE.md's layout block

**Problem.** In the "Layout" code block in `CLAUDE.md`, line 18 has two entries merged together:

```text
  test_units.py          # pure functionsv  test_pipeline.py       # end-to-end runs against the fake agent
```

A newline was lost and replaced with a stray `v`. Agents read this file first, so the layout
should be accurate.

**Change.** Split it into two lines:

```text
  test_units.py          # pure functions
  test_pipeline.py       # end-to-end runs against the fake agent
```

**Files.** `CLAUDE.md`.

**Verify.** `grep -n "functionsv" CLAUDE.md` prints nothing, and the block lines up with the
entries around it.

## 9. (Lower priority) `--step-timeout MINUTES` so a hung agent can't stall a run forever

**Problem.** The tool is meant to be started and left for about an hour. A harness that hangs, on
a stuck network call or a tool waiting on input it will never get, blocks `subprocess.run` with no
time limit. The run never finishes, never records a failure, and `--watch` shows `running`
indefinitely. `docs/decisions.md` doesn't address timeouts. It does set "flags only", which this
follows.

**Change.**

- Add `--step-timeout MINUTES` (float, default: none, meaning no limit, so existing behaviour is
  unchanged).
- Don't rely on `subprocess.run(timeout=...)`: it kills only the direct child, and harnesses may
  spawn grandchildren that outlive it. Instead:
  1. Start the child with `subprocess.Popen(..., start_new_session=True)`.
  2. Call `proc.wait(timeout=seconds)`.
  3. On `subprocess.TimeoutExpired`, kill the whole process group as a best effort:
     `os.killpg(proc.pid, signal.SIGKILL)`, ignoring `ProcessLookupError`.
  4. Call `proc.wait()`, then raise `PipelineError(f"{phase} timed out after {minutes}m; see {log}")`.

  Put this in one small helper used by both `Run.agent` and `Run.setup`, with one comment saying
  why the process group is killed.
- Validate in `main`, in the same style as `--rounds`: `parser.error` if the value is `<= 0`.
- Caveat: with `start_new_session=True`, Ctrl-C in the terminal no longer reaches the harness
  directly. The helper must catch `KeyboardInterrupt`, kill the group the same way, and re-raise,
  so interrupting a run still stops its agent.

If the implementer judges this too speculative after items 1–8, drop it and say why in the notes
file. It's independent of the other items.

**Files.** `auto_improve.py` (`main`, `Run.agent`, `Run.setup`), `tests/e2e/fake_agent.py` (reuse
`FAKE_DELAY`), `tests/test_pipeline.py`, `README.md` (options table), `docs/architecture.md`.

**Verify.** New test: `FAKE_DELAY=5` and `--step-timeout 0.01` (0.6s) give exit 1 within a couple
of seconds, and the status says `failed: plan timed out`. `--dry-run --step-timeout 0` and
`--step-timeout -1` each give an argparse error (exit 2, via `SystemExit`; use
`pytest.raises(SystemExit)`). Write these as two separate tests. Run the full suite and confirm
that a run without `--step-timeout` behaves exactly as before.

---

## Considered and deliberately left out

- **Widening `CLAUDE_ALLOWED_TOOLS`** (npm, cargo, go, pytest...). The docs already say to widen it
  when a command keeps being refused. Guessing at other ecosystems is speculative.
- **Requiring harness binaries on `PATH` only for real runs, not `--dry-run`.** This is arguably
  useful, but low value, and `preflight` is simpler as it is.
- **Committing a critique of the final revised plan when `--rounds` runs out on REVISE.** This
  changes the loop's cost and shape, so it's the owner's call, not a fix.
- Anything in `docs/decisions.md` under "Ideas discussed but not built" or "Alternatives considered
  and rejected" (`--resume`, a review pass, draft PRs, a config file, an adapter system, dropping
  the run ID from file names).

## Rejected feedback

Almost every point in the round-1 critique was taken. The changes are in items 1–7 and 9: the
item 2/3 exception ordering, the `after is None or after == before` condition, durable warning
text, flushing on both watch exit paths, split unknown-run tests, `FAKE_VERDICT` semantics,
process-group killing, and the new detached-HEAD and unexpected-exception tests. The following
were taken only in part, or deliberately left alone:

- **"Cleanup of dead-pid status vs running check": no production change.** The critique itself
  said this isn't a bug. Item 7 adds `run_status` tests for stale and running, and nothing more is
  needed.
- **Item 9's process-group handling: one addition the critique didn't ask for.** The Ctrl-C
  caveat was added, because `start_new_session=True` would otherwise stop interrupts reaching the
  harness. That would regress the existing `interrupted` handling. Noting it here because it goes
  beyond the critique.
- **Item 5: still a warning, not a failure.** The critique agreed. Recorded here because a
  stricter reviewer might want the run to fail. Failing would throw away a useful plan and
  critique commit when the implementer legitimately drops every item.
