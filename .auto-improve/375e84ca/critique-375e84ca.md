# Critique of improvements-375e84ca.md (revised)

The revision addresses the substantive issues from the previous critique. I re-checked the plan against `auto_improve.py`, tests, fake agent, and docs. The plan is now implementable as written, stays within the settled constraints (one stdlib-only file, no adapter framework/config, no made-up session IDs, no silent discard, flags only), and the ordering/dependencies are coherent.

## What was fixed well
- **Item 2 / Item 3 sequencing is now explicit.** Item 2 states it will catch `subprocess.CalledProcessError` while `Run.git()` still raises it (detached `symbolic-ref --quiet` is the case), and item 3 explicitly includes updating that catch to `PipelineError`. This avoids the regression I flagged.
- **Item 4 now specifies the correct failure condition.** `after is None or after == before` covers missing, deleted, and unchanged outputs. Capturing the plan fingerprint immediately before `revise-N` and comparing after (non-dry-run) is the right placement. The note that `FAKE_SKIP` must still emit normal JSON events preserves harness-contract coverage.
- **Item 5 is pinned down.** Recording `pre_implement` in `implement()` (real runs only), counting in `finish()`, and warning from `summary()` is clear. The message avoids `--watch` when logs/worktree are gone and points at durable artifacts (`notes` on branch, or the removed-log explanation / kept worktree path). Warning-not-failure is a reasonable, documented choice.
- **Item 6 covers both watch exit paths** (final status and worktree disappeared) and notes the `FAKE_FAIL` side effect scope.
- **Item 7 is clearer.** Unknown-run cases are split into two tests, and `FAKE_VERDICT=none` semantics are specified (critique step only; write/update critique file but omit `VERDICT:` line).
- **Item 9 is safer.** Process-group timeout handling uses `Popen` + `start_new_session=True` + `os.killpg` on timeout, validates `<= 0` via `parser.error`, and includes the important `KeyboardInterrupt` cleanup/re-raise caveat for the new session.

## Remaining issues (minor, non-blocking but worth following during implementation)
- **Item 2 branch check details:** when `symbolic-ref` succeeds but returns a different branch, include that branch name in the error as planned. When it raises `CalledProcessError` (detached HEAD), report `a detached HEAD`. Also keep this check before staging/committing in `finish()` so no plan commit is created on the wrong ref.
- **Item 5 edge wording:** the "worktree kept because it's dirty" branch in `summary()` should be conditioned on `self.dirty` (which is already tracked). If notes were committed, pointing to `<notes_rel> on <branch>` is still fine; the key is not to point at removed logs. The plan's bullets already imply this, but implementer should pick one clear message path.
- **Item 3 scope:** wrapping module-level `git()` means `watch/cleanup/find_worktree` errors become `PipelineError`s (good for CLI). Tests that call `ai.watch()` directly already expect `PipelineError` in the relevant case; no issue, just keep assertions aligned with the new message format (`git ... failed:`).
- **Item 9 implementation mechanics:** the timeout helper should preserve existing behavior (cwd/worktree, stdin DEVNULL, stdout/stderr to log file in `agent()`, same for setup log). After `TimeoutExpired`, killpg best-effort, `wait()` to reap, then raise `PipelineError`. Also ensure `signal` is imported. These are implied but easy to miss.

## Items confirmed against code
- Item 1: `finish()` currently commits without pathspec (`auto_improve.py:424-432`) — real discard risk.
- Item 2: no HEAD/branch validation in `finish()`; `summary()` diffs `base..self.branch` (`auto_improve.py:440`) so wrong-branch commits would be misreported.
- Item 3: `Run.git()`/`git()`/`execute()` behave as described (`auto_improve.py:293-297, 456-468, 474-476, 688-690`).
- Item 4: critique freshness is mtime-only; revise has no freshness check (`auto_improve.py:382-411`).
- Item 5: implement has no postcondition and summary only reports commit count (`auto_improve.py:409-452`).
- Item 6: `watch()` exits on final status/worktree removal without flushing `partial` (`auto_improve.py:591-607, 618-623`).
- Item 8: CLAUDE layout corruption is present (`CLAUDE.md`).

No blocking design gaps remain. The remaining notes are implementation details already bounded by the plan's text.

VERDICT: NO_MAJOR_ISSUES
