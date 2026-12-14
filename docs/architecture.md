# Architecture

Everything lives in one file, `auto_improve.py`. It's a single-file
[uv script](https://docs.astral.sh/uv/guides/scripts/) with an inline `# /// script` header, uses
only the standard library, and needs Python 3.12 or newer. Its sections, in order:

| Section | What's in it |
|---|---|
| Harnesses | `claude_cmd`, `opencode_cmd`, `TOOLS`, `SESSION_ID_RE`, `CLAUDE_ALLOWED_TOOLS`. See [harnesses.md](harnesses.md). |
| Prompts | `PREAMBLE`, `PLAN_PROMPT`, `CRITIQUE_PROMPT`, `RECRITIQUE_PROMPT`, `REVISE_PROMPT`, `IMPLEMENT_PROMPT`, `RETRY_PROMPT`, `FOCUS_PLAN`, `FOCUS_CRITIQUE`. See [prompts.md](prompts.md). |
| Focus guidance | `PLACEHOLDERS` registry, `read_focus`, `expand_placeholders`, `placeholder_help`. |
| Pipeline | `parse_verdict`, `Spec` / `parse_spec`, `PipelineError`, and the `Run` class, which does one pipeline run. |
| Watch & cleanup | `find_worktree`, `run_status`, `format_event`, `watch` / `watch_once`, `cleanup`. |
| Config file | `CONFIG_FILE`, `CONFIG_EXCLUDED`, `config_actions`, `load_config`, `generate_config`. |
| CLI | `build_parser`, `check_args`, `main()`, which dispatches to `watch`, `cleanup`, `generate_config` or `Run(...).execute()`. |

## Startup and `auto-improve.toml`

`main()` finds the repo root first, then `load_config` reads `<root>/auto-improve.toml` if it's there.

- The keys are the parser's long options minus `CONFIG_EXCLUDED` (`yolo`, `dry-run`, `watch`,
  `cleanup`, `generate-config`). A new flag is therefore settable in the file automatically.
  Exclude it there if it shouldn't be.
- Each value is turned back into `--key=value` and parsed by a second parser whose `error` raises
  `PipelineError("auto-improve.toml: ...")`. Type conversion, `parse_spec` and `check_args` are
  the same as for flags.
- The resulting namespace is passed to `parser.parse_args(namespace=...)`. argparse only fills in
  defaults for attributes the namespace lacks, so flags override the file, and the file overrides
  the defaults.
- `generate_config` walks the same key list and writes each key's help text and current value.
  Keys that are `None` are written commented out, using an example from `CONFIG_EXAMPLES`.

## A run, step by step (`Run.execute`)

1. **`preflight`:** check that each harness binary is on `PATH` and that `--base` is a commit.
   If your checkout has uncommitted changes, print a note that they won't be included.
2. **`create_worktree`:**
   - Print the run ID.
   - Run `git worktree add -b auto-improve/<id> <worktree-dir>/<repo>-<id> <base>`, creating
     `--worktree-dir` (default `~/.auto-improve/worktrees`) first. A relative `--worktree-dir` is
     resolved from the repo root. `--watch` and `--cleanup` find the worktree through
     `git worktree list`, so they work wherever it is.
   - Create `.auto-improve/<id>/logs/`.
   - Write `.auto-improve/.gitignore`, containing `*`, so all working files are ignored.
   - Write the status file.
3. **`setup`:** run `--setup` in the worktree with `SOURCE_REPO` set to the original checkout.
   Its output goes to `logs/00-setup.log`.
4. **`plan`:** the first planner call. If the plan file wasn't written, it's asked again (see
   "Asking again" below), then the run fails.
5. **`critique_loop`,** for each round up to `--rounds`:
   - **Critic call:** the first round starts a new session; later rounds resume it.
   - **Write check:** the critique file must be written or updated, or the critic is asked again
     and the run fails if it still isn't. "Updated" is
     judged by `fingerprint` (modification time in nanoseconds, size and a SHA-1 of the contents),
     so a rewrite within one coarse timestamp tick still counts, and a deleted file fails.
   - **Snapshot:** copy the critique to `critique-<id>-round-N.md`.
   - **Verdict:** read it with `parse_verdict`, which finds the last `VERDICT: REVISE|NO_MAJOR_ISSUES`
     (case-insensitive, ignoring markdown such as `**`). A missing verdict counts as REVISE.
   - **Next:** `NO_MAJOR_ISSUES` stops the loop. Otherwise a revise call resumes the planner
     session, and the plan file must change (same `fingerprint` check, same asking again). The
     revise prompt always asks for a "Rejected feedback" section, so an untouched plan means the
     step failed.
6. **`implement`:** a new session using the implement spec. HEAD is recorded first, so `finish` can
   count the implementer's commits.
7. **`finish`:**
   - Check that the worktree is still on `auto-improve/<id>`. If the implementer switched branch or
     left HEAD detached, the run fails and the worktree is kept; nothing is switched back
     automatically.
   - Commit the plan, the final critique and the implementation notes (if the file exists) with
     `git add -f`, because they're in an ignored folder. The message is "Add auto-improve plan and
     critique (run <id>)", plus a `Focus:` body if `--focus` was given. The commit names those
     files as a pathspec, so anything else the implementer left staged stays out of it and keeps the
     worktree dirty.
   - Set the status to `done`. This happens before removal, so `--watch` sees it.
   - If `git status --porcelain` is clean, remove the worktree. If the implementer left
     uncommitted changes, keep it.
8. **`summary`:** print the branch, focus, the verdict for each round, the committed files and
   `git log base..branch`. If the implementer made no commits it prints a warning pointing at the
   notes file on the branch, or at the logs if the worktree was kept. This is deliberately a
   warning, not a failure: the implementer may legitimately drop every item and explain why in
   the notes, and the plan and critique are still worth committing.

If any step raises `PipelineError` or the run is interrupted with Ctrl-C, the status file records
`failed: <message>` or `interrupted`, and the worktree is kept. An unexpected exception records
`failed: unexpected <Type>: <message>` and is re-raised.

### Asking again

Plan, critique and revise steps go through `Run.agent_writing`, which fingerprints the step's file
before the call. If the file is then missing or unchanged, it prints `<file> missing or unchanged;
asking again` and makes one more call, `<phase>-retry` (its own step number and log), which
resumes the same session with `RETRY_PROMPT`. If the file still isn't written, the run fails with
a message ending "even when asked again". One retry is the limit: an agent that ignores two direct
instructions is unlikely to manage a third, and each call costs a step's worth of time and tokens.
The implement step isn't retried, because it has no single file to check and no session to resume.

### Step timeout

`--setup` and every agent step run through `Run.run_logged`, which starts the command in its own
process group (`start_new_session=True`) with output to its log. With `--step-timeout MINUTES`, a
step that runs longer has its whole process group killed (a harness may spawn children that would
outlive killing just the direct child), and the run fails with `<phase> timed out after Nm`.
Because the child is in its own session, Ctrl-C in the terminal no longer reaches it directly, so
`run_logged` also kills the group on `KeyboardInterrupt` before re-raising. Without
`--step-timeout` there is no limit.

## Sessions and roles

`Run.agent(phase, spec, template, role=None, extra="")` runs one step. Steps with the same `role`
(`"planner"` or `"critic"`) continue the same agent session. The first call for a role passes no
session ID. The harness creates the session and prints its ID in its JSON output, and `agent()`
reads it with `SESSION_ID_RE` and stores it in `Run.sessions[role]`. Later calls for that role
resume the session with that ID. The implementer has no role, so it always starts fresh.

**Never generate session IDs in the script.** opencode's free service rejects client-chosen IDs;
see [harnesses.md](harnesses.md).

## Files of a run

Inside the worktree, everything is in `.auto-improve/<id>/` (referred to as `art` in code):

| File | Purpose |
|---|---|
| `improvements-<id>.md` | The plan. Written by the planner and committed at the end. |
| `critique-<id>.md` | The critic's working file, overwritten each round. The final version is committed. |
| `critique-<id>-round-N.md` | A snapshot of each round. Not committed. |
| `implementation-notes-<id>.md` | Written by the implementer only if it drops an item. Committed if present. |
| `logs/NN-<phase>.log` | Raw harness output, one JSON event per line. `00-setup.log` is plain text. |
| `logs/NN-<phase>.cmd` | The exact command that was run (`shlex.join`). |
| `status` | `running pid=N`, `done`, `failed: …` or `interrupted`. |

File names include the run ID even though the folder already does, so copies stay identifiable.

## Watch and cleanup

Neither of these needs a `Run`: they locate the run on disk.

- **`find_worktree(run_id)`:** parses `git worktree list --porcelain` to find the worktree on the
  branch `auto-improve/<id>`.
- **`run_status(art)`:** reads the status file and returns `running`, `stale` (when the recorded PID
  is no longer alive) or the final status.
- **`watch`:**
  - Each poll, it reads new bytes from every `logs/*.log` file, tracking a read position for each.
  - Each new line goes through `format_event`, which handles Claude's `stream-json` output,
    opencode's `--format json` output and plain text.
  - It prints a notice when a `*.md` file's modification time changes. Round snapshots are skipped.
  - It exits on a final status, or when the worktree disappears because a successful run removed
    it. Before exiting it prints any last line still held back for lack of a trailing newline
    (`flush_partials`), since a failure's most useful line, such as opencode's plain-text
    `Error: ...`, often ends that way.
  - It reads the status *before* draining the logs, so the last lines aren't missed.
- **`cleanup`:** refuses while the status is `running`. Otherwise it runs
  `git worktree remove --force` (or `git worktree prune` if the worktree is already gone), then
  `git branch -D auto-improve/<id>`.

## Error handling conventions

- Expected failures raise `PipelineError(message)`. `main` prints `error: <message>` and returns 1.
- Every git call goes through `git()` (or `Run.git`, which wraps it). A failing git command raises
  `PipelineError("git <args> failed: <git's stderr>")`, so it shows as a clean error, never a
  traceback.
- Any other exception is a bug: `execute` records `failed: unexpected <Type>: <message>` in the
  status file, keeps the worktree, and re-raises so the traceback is still shown.
- Each agent step must exit 0. Its output must also be checked, because a tool can exit 0 having
  done nothing. opencode does this on some errors, which is why the plan, critique and revised
  plan are all checked.
- argparse misuse goes through `parser.error` (exit 2). Ctrl-C returns 130.
