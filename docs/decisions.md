# Design decisions

This records why the tool is the way it is, and what its owner asked for, so later sessions don't
undo deliberate choices. Treat each entry as settled unless the owner asks to change it.

## Where it came from

The owner improved projects with a manual, multi-session workflow:

1. Ask an agent to examine the project and list improvements, then write them as a plan.
2. In a different harness (e.g. Claude for the plan, opencode for the critique), critique the plan
   into a markdown file.
3. Have the plan's author incorporate the critique. Repeat steps 2–3 one or more times.
4. In a fresh session, implement the plan on a feature branch. Use subagents where possible, and
   make each improvement a separate commit so unwanted ones are easy to drop.

The only step that really needs a human is reviewing the result. This tool automates everything
else: kick it off, come back about an hour later, and find a branch.

## Decisions

| Decision | Why |
|---|---|
| Harness and model chosen per phase with `--plan/--critique/--implement HARNESS[:MODEL]` | Any combination, all the same or all different. Choosing claude or opencode for a phase was arbitrary in the original workflow. |
| Model strings passed **verbatim** to the harness's `--model` | Owner's explicit preference: no mapping table, no aliases. |
| Flags, plus an optional **project-local `auto-improve.toml`**; flags override it | Good settings vary by project (e.g. `--max-improvements` small on a large codebase). The owner reversed the earlier "flags only" choice for this. Keys match the long flag names. There's no user-level or global config file. |
| `yolo`, `dry-run`, `watch`, `cleanup` can't be set in `auto-improve.toml` | Bypassing permissions must be chosen per run, never inherited from a file in a (possibly cloned) repo. The others are per-invocation actions. Unknown keys are an error. |
| `--generate-config` writes a starter file and never overwrites | Owner asked for it, so nobody has to remember the format. It's built from the parser, so it stays in sync with the flags. |
| **No adapter framework**: one function per harness | Owner judged a pluggable adapter system premature with only two harnesses. Keep it simple until there's a real need. |
| Python as a single-file uv script, standard library only | Easy to copy and run anywhere `uv` exists. pytest is a dev-only extra. |
| Work happens in a **git worktree** on `auto-improve/<id>` | Your checkout is never touched, and you can keep working during a run. |
| Worktrees go in **`~/.auto-improve/worktrees/<repo>-<id>`** by default; `--worktree-dir` overrides it | Kept worktrees from failed runs were piling up as siblings of the checkout. Outside the project, nothing walks into the worktree (your test runner, linters, IDE) and the agents don't walk up into your checkout's `CLAUDE.md`/`AGENTS.md` or `node_modules`. |
| Unique **run ID** in every name (branch, worktree, files) | Never collides with existing files (e.g. a stray `improvements.md`) or earlier runs. |
| Files under **`.auto-improve/<id>/`** | Owner asked that committed plan/critique files go in a folder named after the run. |
| On success: **commit the plan and final critique, then remove the worktree**, leaving just the branch | Owner's request. An earlier version left files only in the worktree, and removing the worktree lost them. |
| Keep the worktree if the implementer left uncommitted changes, or if the run failed | Never throw away work silently. `--cleanup` removes it later. |
| The harness assigns session IDs; the script reads them from the output | opencode rejects made-up IDs with a misleading error. See [harnesses.md](harnesses.md). |
| Logs are raw JSON, streamed live | They work with `--watch` and `jq`. The command goes in a separate `.cmd` file so logs are pure event streams. |
| `--watch` shows activity plus notices when files are written | Owner chose this over dumping whole files: a plan can be about 500 lines. |
| `--max-improvements N` (default 5) caps the plan; the rest go under "Deferred" | Owner found 20+ item plans too much to review. The planner still explores freely but must rank and keep the top N. Deferred items stay visible in the committed plan. Enforced by the plan, critique, revise and implement prompts, not by parsing the plan. |
| A missing verdict counts as REVISE | When unsure, take the critique seriously. `--rounds` still bounds the loop. |
| The planner records a "Rejected feedback" section | Stops it accepting everything, and records where the models disagreed. |
| **No desktop notifications** | Owner asked for them to be removed. |
| `--focus` *adds to* the generic plan prompt rather than replacing it | Owner wants open-ended exploration by default, with optional steering. The preamble always stays. |
| The critic also sees the `--focus` guidance | Otherwise it marks plans down for deliberately excluded areas, or misses drift away from the focus. |
| Placeholders: **only `${NAME}`**, never bare `$NAME` | Owner's preference: more explicit, and less likely to be triggered by accident. |
| Unknown `${NAME}` is an error | Catches typos like `${PROJECT_ROT}` before a run starts. |
| Placeholders defined in one `PLACEHOLDERS` table that also drives `--help` | Owner expects to add more placeholders later. |
| `${PROJECT_ROOT}` is the worktree, not the original checkout | It's where the agents actually work. |
| `--setup CMD` with `$SOURCE_REPO` | Keeps per-project bootstrap (copying `.env`, building a venv) out of the tool. |

## Alternatives considered and rejected

These came up while the tool was designed. Don't propose them again without a new reason.

| Rejected | Chosen instead | Why |
|---|---|---|
| A bash script (the first sketch) | Python uv script | Bash gets awkward as options grow; Python is easier to test. |
| A user-level config file (`~/.config/auto-improve/config.toml`) plus flag overrides | Flags, plus a project-local `auto-improve.toml` | Settings vary by project, not by user. (Flags only was the first choice; the owner later added the project file.) |
| A pluggable adapter system for harnesses | One `*_cmd` function per harness | Owner: "way too premature" with two harnesses that are both `<tool> -p prompt`-style calls. |
| Copying run files to `.git/auto-improve/<id>/` so they survive worktree removal | Commit the plan and critique to the run's branch | Owner wanted the results on the branch itself. |
| Worktrees as siblings of the checkout (`<parent>/<repo>-auto-improve-<id>`) | `~/.auto-improve/worktrees/` | Kept worktrees cluttered the directory holding your projects. |
| Nesting worktrees inside the checkout's `.auto-improve/` | `~/.auto-improve/worktrees/` | Agents would also load the checkout's `CLAUDE.md`/`AGENTS.md`; your test runner and linters would find a second copy of the project; Node would resolve the checkout's `node_modules`. Still possible with `--worktree-dir .auto-improve`. |
| Worktrees under `<repo>/.git/` | `~/.auto-improve/worktrees/` | Claude Code guards writes inside `.git`. |
| `--watch` printing whole plan and critique files as they change | Activity lines plus a notice when a file is written | Plans run to roughly 250–500 lines. |
| `--watch` showing only step start and finish | Activity lines plus file notices | Too little to follow a run. |
| Naming the option `--plan-prompt` | `--focus` | `--plan-prompt` reads as if it replaces the prompt; the guidance is only added to it. |
| `--focus` taking inline text only | Inline text or `@FILE` | Long guidance is awkward as a quoted shell string. |
| Subagents committing in parallel, each in its own worktree, with the main agent cherry-picking their commits in order | Subagents may edit, but the main agent makes every commit | Works, but fragile. Parallel commits in one shared worktree tangle. |
| Bare `$NAME` placeholders alongside `${NAME}` | `${NAME}` only | More explicit, and less likely to be expanded by accident. |

## Working conventions the owner uses

- Each change is a separate, isolated commit with a clear message.
- Commit directly to `main` in this repo; don't cut feature branches.

## Ideas discussed but not built

- `--resume <id>`: continue a failed run from the step that failed.
- An extra review pass, e.g. running a code review over the branch and writing `review.md`.
- Pushing the branch and opening a draft PR, using the plan as the description.
- Fetching the base branch before cutting the worktree. The first sketch ran
  `git fetch origin main`. The tool doesn't: it cuts from the local `--base` branch, which may be
  behind the remote.
- Running the implement step as a scheduled cloud agent, so it doesn't depend on the laptop staying
  awake. Planning is cheap enough to keep local.
- Tightening what counts as a "major issue" in the critique prompts. In the first real run the critic
  returned `REVISE` in both rounds, so the loop never stopped early (see [testing.md](testing.md)).
- Dropping the run ID from file names inside `.auto-improve/<id>/` (e.g. `improvements.md` rather
  than `improvements-<id>.md`). It's redundant now that the folder carries the ID, but it keeps
  copied files distinguishable. Offered to the owner; not decided.
