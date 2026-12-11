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
| Flags only; **no config file** | Owner's choice. |
| **No adapter framework**: one function per harness | Owner judged a pluggable adapter system premature with only two harnesses. Keep it simple until there's a real need. |
| Python as a single-file uv script, standard library only | Easy to copy and run anywhere `uv` exists. pytest is a dev-only extra. |
| Work happens in a **git worktree** on `auto-improve/<id>` | Your checkout is never touched, and you can keep working during a run. |
| Unique **run ID** in every name (branch, worktree, files) | Never collides with existing files (e.g. a stray `improvements.md`) or earlier runs. |
| Files under **`.auto-improve/<id>/`** | Owner asked that committed plan/critique files go in a folder named after the run. |
| On success: **commit the plan and final critique, then remove the worktree**, leaving just the branch | Owner's request. An earlier version left files only in the worktree, and removing the worktree lost them. |
| Keep the worktree if the implementer left uncommitted changes, or if the run failed | Never throw away work silently. `--cleanup` removes it later. |
| The harness assigns session IDs; the script reads them from the output | opencode rejects made-up IDs with a misleading error. See [harnesses.md](harnesses.md). |
| Logs are raw JSON, streamed live | They work with `--watch` and `jq`. The command goes in a separate `.cmd` file so logs are pure event streams. |
| `--watch` shows activity plus notices when files are written | Owner chose this over dumping whole files: a plan can be about 500 lines. |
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

## Working conventions the owner uses

- Each change is a separate, isolated commit with a clear message.
- Do work on a feature branch, not `main`.

## Ideas discussed but not built

- `--resume <id>`: continue a failed run from the step that failed.
- An extra review pass, e.g. running a code review over the branch and writing `review.md`.
- Pushing the branch and opening a draft PR, using the plan as the description.
