# Implementation notes (run 375e84ca)

All nine items were implemented, one commit each, in order. Nothing was dropped. The full suite
passes (47 tests, about 8s).

Decisions and deviations from the plan:

- **Item 3:** `Run.git` now delegates to the module-level `git()` (which gained a `cwd` argument),
  so the `CalledProcessError` → `PipelineError` conversion lives in one place.
- **Item 5:** warning precedence is: notes file committed → point at it on the branch; else the
  worktree was kept (dirty) → point at its logs directory; else say the log was removed.
- **Item 7:** `FAKE_VERDICT=none` alone wasn't enough. The fake critic records its prompt in the
  critique file, and the prompt contains the examples `VERDICT: REVISE` / `VERDICT: NO_MAJOR_ISSUES`,
  which `parse_verdict` picked up. With `FAKE_VERDICT=none` the fake agent now also drops the colon
  from those examples in the recorded prompt (documented in `docs/testing.md`).
  `test_setup_runs_in_worktree_with_source_repo` compares resolved paths, because on macOS
  `git rev-parse --show-toplevel` returns `/private/var/...` while pytest's `tmp_path` is `/var/...`.
  Sanity check: making `parse_verdict` always return `None` fails two tests; reverted.
- **Item 9:** the agent and setup steps share `Run.run_logged`, plus a module-level `kill_group`
  helper used on both the timeout and the Ctrl-C paths.
