# Testing

## Automated tests

```bash
uv run --with pytest python -m pytest        # everything, takes a few seconds
uv run --with pytest python -m pytest -k focus
```

pytest is only needed for development; the script itself stays standard-library only.

- **`tests/test_units.py`:** pure functions, including spec parsing, harness commands, the session-ID
  regex, verdict parsing, placeholders, `read_focus`, `format_event` and `run_status`.
- **`tests/test_pipeline.py`:** end-to-end runs of the real `main()` in a throwaway git repo.
  - Every harness is swapped for `tests/e2e/fake_agent.py`.
  - These tests cover the whole flow: the worktree, critique rounds, the verdict stopping early, a
    missing verdict counting as REVISE, `--rounds` running out, `--max-improvements` reaching the
    plan, critique, revise and implement prompts, `--focus` reaching the right prompts, `--setup` (with `$SOURCE_REPO`, and failing), `--dry-run` creating nothing, the final
    commit, worktree removal, the write checks on each step, the implementer leaving staged files
    or another branch, the no-commits warning, clean git errors, `--watch` replaying a failed run
    or pointing at the branch of a finished one, and `--cleanup` (including refusing a running run
    and unknown run IDs), and `--step-timeout` killing a hung step. They also cover `auto-improve.toml`: it supplies
    settings, flags override it, `@FILE` focus is relative to the repo root, unknown or excluded
    keys and bad values or TOML are rejected, and `--generate-config` round-trips the defaults,
    keeps other flags and never overwrites.
- **`tests/conftest.py`:**
  - The `ai` fixture loads a **fresh copy** of `auto_improve.py` for each test, so monkeypatching
    `TOOLS` and similar stays isolated.
  - The `repo` fixture builds a throwaway repo with git's global config disabled (no user hooks)
    and a fixed author.
  - The `cli` fixture runs `main()` in-process with harnesses faked, and returns
    `(exit_code, output, run_id)`, where `output` is stdout followed by stderr.

### The fake agent

`tests/e2e/fake_agent.py PROMPT [SESSION_ID]` behaves like a harness:

- It prints Claude-style `stream-json` events, including a session ID.
- It works out which step it's in from the prompt text and does that step's job.
- It writes **the prompt it received** into the plan and critique files. Tests can therefore read
  the committed files to check exactly what each step was sent.
- The first critique says `VERDICT: REVISE` and later ones say `NO_MAJOR_ISSUES`.

Environment variables control it:

- `FAKE_FAIL=plan|critique|revise|implement` makes it exit 1 at that step. Before exiting it prints
  a JSON error event, then `Error: fake failure` as plain text with no trailing newline.
- `FAKE_SKIP=plan|critique|revise|implement` makes it exit 0 at that step, with its usual events,
  but without doing the step's work. This simulates opencode's silent failures.
- `FAKE_SKIP_ONCE=plan|critique|revise` does the same, but does the work when the step is asked
  again with `RETRY_PROMPT`. The fake agent recognises that prompt and works out which step it is
  from the file it names.
- `FAKE_VERDICT=none` makes the critic write its file as usual but leave out the `VERDICT:` line
  (it also drops the colon from the `VERDICT:` examples in the prompt it records).
- `FAKE_LEAVE=staged` makes the implementer stage an extra, uncommitted `LEFTOVER` file after
  committing. `FAKE_LEAVE=switched` makes it switch to a new branch `elsewhere`, and
  `FAKE_LEAVE=detached` makes it detach HEAD.
- `FAKE_DELAY=0.5` slows it down so `--watch` can be seen updating live (and, with a large value, lets
  a test hit `--step-timeout`).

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

## Real runs so far

The tool was built inside another, private project and tried there with:

```bash
--yolo --rounds 2 --plan claude:claude-opus-5-5 --critique opencode:opencode/big-pickle \
  --implement claude:claude-opus-5-5
```

- **First run: failed at `critique-1` after 0.0m.** The plan step took 1.5m and wrote 259 lines.
  The critic failed with "Free usage limit reached" because the script had made up a session ID
  (see [harnesses.md](harnesses.md)).
- **Second run: succeeded, about 19 minutes in total.**

  | Step | Time |
  |---|---|
  | plan | 2.0m |
  | critique-1 | 5.9m |
  | revise-1 | 1.5m |
  | critique-2 | 3.8m |
  | revise-2 | 0.6m |
  | implement | 5.5m |

  - The final plan had 7 numbered sections, a "Rejected feedback" section, and 495 lines.
  - The implementer made 7 commits, one per section.
  - The critic returned `REVISE` in both rounds, so the loop never stopped early.
  - This run predates committing the plan and critique to the branch. The worktree was then removed
    by hand, so the files had to be recovered from transcripts (below). That incident is why runs
    now commit those files and remove the worktree themselves.

Not yet exercised against real models (only against the fake agent): `--focus`, the final
plan-and-critique commit, automatic worktree removal, and `--cleanup`.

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
