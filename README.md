# auto-improve

Unattended, adversarial improvement runs for any git repository, driven by terminal coding agents
such as [Claude Code](https://claude.com/claude-code) and [opencode](https://opencode.ai).

One command runs the whole loop:

1. **Plan:** an agent examines the project and writes an improvement plan.
2. **Critique:** a second agent, ideally a different tool or model, critiques the plan against
   the real codebase and ends with a verdict.
3. **Revise:** the planner incorporates the critique, and records any feedback it rejects and why.
   Steps 2 and 3 repeat until the critic finds no major issues, or until `--rounds` is reached.
4. **Implement:** a fresh agent session implements the plan as one isolated commit per improvement,
   running the project's tests before each commit.

All of this happens in a separate git worktree under `~/.auto-improve/worktrees/` (change it with
`--worktree-dir`), so your checkout is never touched. When a run
succeeds, the result is a branch `auto-improve/<run id>`. It holds the implementation commits,
plus a final commit with the plan and the final critique in `.auto-improve/<run id>/`. Review it,
drop any commits you don't want, and merge.

## Requirements

- [uv](https://docs.astral.sh/uv/). The script is a single-file uv script with no third-party
  dependencies, and uv supplies Python 3.12+.
- git.
- At least one supported agent CLI, installed and logged in:
  - `claude` (Claude Code)
  - `opencode`, with a provider connected. Its free models can be rate-limited.

## Install

Put the script on your `PATH`, for example:

```bash
ln -s "$PWD/auto_improve.py" ~/bin/auto-improve
```

## Usage

Run it from inside the repository you want to improve:

```bash
auto-improve --plan claude:opus --critique opencode:openai/gpt-5 --implement claude:sonnet
```

Each phase takes `HARNESS[:MODEL]`. The model string is passed to that tool's own `--model` flag
exactly as written: there's no mapping or aliasing. Leave the model out to use the tool's default.
To see the valid models:

- **opencode:** run `opencode models`.
- **claude:** use an alias (`opus`, `sonnet`, `haiku`, `fable`) or a full model ID.

| Option | Meaning |
|---|---|
| `--plan`, `--critique`, `--implement` | Harness and model for each phase. All three are required to start a run. |
| `--rounds N` | Maximum number of critique/revise cycles (default 2). |
| `--max-improvements N` | Most improvements the plan may include (default 5). The planner ranks everything it finds, keeps the top N, and lists the rest under "Deferred" in the plan, where they're recorded but not implemented. |
| `--step-timeout MINUTES` | Fail the run if `--setup` or any single agent step runs longer than this (default: no limit). The step's whole process group is killed. |
| `--base BRANCH` | Branch to cut the worktree from (default `main`). |
| `--worktree-dir DIR` | Where run worktrees go, as `DIR/<repo>-<run id>` (default `~/.auto-improve/worktrees`). A relative `DIR` is relative to the repo root. |
| `--setup CMD` | Shell command run in the new worktree before any agent starts, for example to copy a `.env` and build a virtualenv. `$SOURCE_REPO` is set to your original checkout. Single-quote it. |
| `--focus TEXT\|@FILE` | Steer the plan toward an area. See below. |
| `--yolo` | Bypass harness permission checks. Without it, Claude gets an allowlist of common tools, and opencode uses your own permission config. |
| `--dry-run` | Print each command that would run, without running anything. |
| `--generate-config` | Write a starter `auto-improve.toml` at the repo root. See below. |
| `--watch RUN_ID` | Follow a run live from another terminal. |
| `--cleanup RUN_ID` | Remove a run's worktree (if any) and its branch. |

### A real example

```bash
auto-improve --yolo \
  --plan claude:claude-opus-5-5 --critique opencode:opencode/big-pickle --implement claude:claude-opus-5-5 \
  --rounds 2 --setup 'cp "$SOURCE_REPO/.env" .env && make setup'
```

### Per-project config: `auto-improve.toml`

Good settings vary by project. A large codebase might want a small `--max-improvements` so each
branch stays reviewable, while a small one can take more. Put an `auto-improve.toml` at the root of
the repository and it supplies the defaults for runs there:

```toml
plan = "claude:opus"
critique = "opencode:openai/gpt-5"
implement = "claude:sonnet"
max-improvements = 3
step-timeout = 30
setup = 'cp "$SOURCE_REPO/.env" .env && make setup'
focus = """
Improve readability; ignore ${PROJECT_ROOT}/tests
"""
```

- Precedence: **command-line flags, then `auto-improve.toml`, then the built-in defaults.**
  Without the file, nothing changes.
- Keys are the long flag names without `--`: `plan`, `critique`, `implement`, `rounds`,
  `max-improvements`, `step-timeout`, `base`, `worktree-dir`, `setup`, `focus`.
- A relative `focus = "@FILE"` path or `worktree-dir` is relative to the repo root.
- An unknown key or a bad value is an error naming the file, before anything runs.
- `yolo` can't be set here. Bypassing permission checks should be chosen each time, not inherited
  from a file in someone's repo. `dry-run`, `watch` and `cleanup` are per-invocation actions, so
  they can't be set here either.
- `auto-improve --generate-config` writes a starter file containing every supported key, each with
  its help text. It writes the defaults, plus any other flags given on the same command line
  (`--generate-config --max-improvements 3`). Keys without a default are written commented out. It
  never overwrites an existing file.
- The run header shows `config` when the file was used.

### Steering with `--focus`

The plan prompt is deliberately generic so that runs can explore freely. `--focus` adds your
guidance to it rather than replacing it. The critic sees the guidance too, and is asked to judge
the plan against it.

```bash
auto-improve ... --focus 'Improve readability, but leave out everything in ${PROJECT_ROOT}/tests'
auto-improve ... --focus @guidance.md
```

Only `${NAME}` placeholders are expanded; a bare `$NAME` is left alone. An unknown `${NAME}` is an
error. `auto-improve --help` lists the available placeholders:

| Placeholder | Value |
|---|---|
| `${PROJECT_ROOT}` | Root of the run's worktree, which is where the agents work. |
| `${RUN_ID}` | The run ID. |
| `${BRANCH}` | The run's branch, `auto-improve/<run id>`. |
| `${BASE}` | The branch the run starts from (`--base`). |

Guidance can't contain `<guidance>` or `</guidance>`, because those tags delimit it in the prompt.

### Watching a run

Every run prints its ID first. To follow it from a second terminal:

```bash
auto-improve --watch 463e489c
```

You'll see a header for each step, a line per agent action (`→ Read src/app.py`,
`→ Bash uv run pytest`), short agent messages, and a notice each time the plan or critique is
written, with the critique's verdict. The watcher exits when the run ends.

### When a run ends

- **Success:** the plan and final critique are committed to the branch, and the worktree is
  removed. The worktree is kept instead if the implementer left uncommitted changes.
- **Failure:** the worktree is kept so you can inspect it, with logs in `.auto-improve/<id>/logs/`.
  Run `auto-improve --cleanup <id>` when you're done.

## Development

```bash
uv run --with pytest python -m pytest      # unit tests + end-to-end runs against a fake agent
```

See [docs/](docs/) for architecture, the harness contract, prompts and testing.

## License

MIT. See [LICENSE](LICENSE).
