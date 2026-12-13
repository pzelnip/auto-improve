# CLAUDE.md

Guidance for agents working on this repository.

## What this is

`auto-improve` runs an unattended **plan → critique ⇄ revise → implement** pipeline over any git
repository, driving terminal coding agents (Claude Code, opencode) headlessly. It produces a branch
`auto-improve/<run id>` with one commit per improvement, plus a final commit holding the plan and
critique. See [README.md](README.md) for usage.

## Layout

```text
auto_improve.py          # the whole tool: single-file uv script, stdlib only, Python 3.12+
tests/
  conftest.py            # fixtures: fresh module per test, throwaway git repo, in-process CLI
  test_units.py          # pure functions
  test_pipeline.py       # end-to-end runs against the fake agent
  e2e/fake_agent.py      # stand-in harness: prints stream-json, writes the prompts it got
docs/
  architecture.md        # how a run works, sessions, file layout, watch/cleanup
  harnesses.md           # the harness contract, claude/opencode details and pitfalls
  prompts.md             # every prompt and why, --focus, placeholders, verdicts
  testing.md             # running tests, the fake agent, manual checks, recovering lost runs
  decisions.md           # settled design decisions and the owner's preferences: read before redesigning anything
```

## Commands

```bash
uv run --with pytest python -m pytest              # all tests (a few seconds, no tokens spent)
uv run --with pytest python -m pytest -k focus     # a subset
./auto_improve.py --help
./auto_improve.py --plan claude --critique opencode --implement claude --dry-run   # show commands only
./auto_improve.py --generate-config   # write a starter auto-improve.toml (per-project defaults; flags override it)
```

## Rules for changes

- **Keep it one file and standard library only.** pytest is a dev-only extra via `uv run --with`.
- **No adapter framework.** A harness is one `*_cmd` function plus a `TOOLS` entry. Follow the
  contract in [docs/harnesses.md](docs/harnesses.md).
- **Never make up session IDs.** Let the harness assign them, and read them from its JSON output.
- **Pass model strings through verbatim.**
- **Placeholders:** add new ones only as `PLACEHOLDERS` entries, so `--help` and validation pick
  them up. Only `${NAME}` is ever expanded.
- **Don't trust exit codes alone.** Check that a step produced its file.
- **Never silently discard work.** Keep the worktree when it's dirty or the run failed.
- If you change prompt wording, check the step detection in `tests/e2e/fake_agent.py`.
- Update the relevant `docs/` page in the same commit as the behaviour it describes.
- Check [docs/decisions.md](docs/decisions.md) before changing anything listed there. Those choices
  were deliberate.

## Workflow

- Commit directly to `main`; don't cut feature branches.
- Each change is a separate, isolated commit.

## Tests

- Avoid comments that restate the test name; favour brevity in tests.
- Avoid loops in test setup: unroll them into explicit calls.
- Follow the arrange/act/assert test structure unless told otherwise.
- Every behaviour change gets a test. Use the fake agent for anything that involves a run.
