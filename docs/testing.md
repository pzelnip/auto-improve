# Testing

## Automated tests

```bash
uv run --with pytest python -m pytest        # everything, takes a few seconds
uv run --with pytest python -m pytest -k focus
```

pytest is only needed for development; the script itself stays standard-library only.

- **`tests/test_units.py`:** pure functions, including spec parsing, harness commands, the session-ID
  regex, verdict parsing, placeholders, `read_focus` and `format_event`.
- **`tests/test_pipeline.py`:** end-to-end runs of the real `main()` in a throwaway git repo.
  - Every harness is swapped for `tests/e2e/fake_agent.py`.
  - These tests cover the whole flow: the worktree, critique rounds, the verdict stopping early,
    `--focus` reaching the right prompts, the final commit, worktree removal, `--watch` replaying a
    failed run, and `--cleanup`.
- **`tests/conftest.py`:**
  - The `ai` fixture loads a **fresh copy** of `auto_improve.py` for each test, so monkeypatching
    `TOOLS` and similar stays isolated.
  - The `repo` fixture builds a throwaway repo with git's global config disabled (no user hooks)
    and a fixed author.
  - The `cli` fixture runs `main()` in-process with harnesses faked, and returns
    `(exit_code, stdout, run_id)`.

### The fake agent

`tests/e2e/fake_agent.py PROMPT [SESSION_ID]` behaves like a harness:

- It prints Claude-style `stream-json` events, including a session ID.
- It works out which step it's in from the prompt text and does that step's job.
- It writes **the prompt it received** into the plan and critique files. Tests can therefore read
  the committed files to check exactly what each step was sent.
- The first critique says `VERDICT: REVISE` and later ones say `NO_MAJOR_ISSUES`.

Environment variables control it:

- `FAKE_FAIL=plan|critique|revise|implement` makes it exit 1 at that step.
- `FAKE_DELAY=0.5` slows it down so `--watch` can be seen updating live.

If you change a prompt's wording, check that the fake agent's step detection still matches. It
looks for "Examine this project", "Critique it", "Re-examine" and "Incorporate".

### Test style

- Keep tests short; no comments that restate the test name.
- No loops in test setup: unroll them into explicit calls.
- Use arrange / act / assert structure.

## Manual checks

**Dry run** (no worktree, no agent calls):

```bash
./auto_improve.py --plan claude:opus --critique opencode --implement claude --dry-run
```

This prints each step's command, with the prompt shown as `<phase prompt>` and the session as
`<planner session>`. Use it to check flags and model strings.

**Real run, cheaply:** use `--rounds 1` with fast models in a small repo. Before changing harness
code, check session handling with two direct calls: start a session, read its ID from the JSON
output, resume with that ID, and ask about something from the first call. See
[harnesses.md](harnesses.md).

## Recovering a lost plan or critique

If the files have gone, for example because a worktree was removed by hand before the plan was
committed:

- **Claude (planner):** replay the `Write` and `Edit` tool calls on the plan file, in order, from
  `~/.claude/projects/<worktree path with / replaced by ->/<session>.jsonl`.
- **opencode (critic):**
  1. Run `opencode session list` from the original repo and find the session by its title.
  2. Run `opencode session export <id>`.
  3. The critic usually writes its file with a shell heredoc, so the text is inside the `command`
     of a `shell` tool call.
