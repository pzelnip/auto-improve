# Harnesses

A *harness* is a terminal coding agent the pipeline can drive headlessly. The supported ones are
`claude` (Claude Code) and `opencode`.

The installed versions when these docs were written (December 2026) were Claude Code 2.1.345
and opencode v2.5.0. If event parsing or `--watch` output
breaks after an upgrade, compare a fresh capture of each tool's JSON output with the shapes below.

## The contract

Each harness is one function in `TOOLS`:

```python
def <name>_cmd(prompt: str, model: str | None, session: str | None, yolo: bool) -> list[str]
```

It returns the command to run. The pipeline runs it with the worktree as `cwd`, stdin set to
`/dev/null`, and stdout and stderr both written to the step's log file. The command must:

1. **Run non-interactively and exit.** A non-zero exit fails the step.
2. **Start a new session when `session` is None,** and resume that session when it's given.
3. **Print JSON events that include the session ID** in a form `SESSION_ID_RE` can find. The regex
   is case-insensitive and matches `"session_?id": "..."`. Claude prints `session_id`; opencode
   prints `sessionID`.
4. **Stream its output.** Printing events as they happen is what makes `--watch` live.
5. **Pass `model` through unchanged** when it's not None. Never map or alias it.
6. **Bypass the harness's permission prompts when `yolo` is true.**

The worktree keeps your own checkout safe, but it isn't a sandbox. With `--yolo`, agents can run
any command with your user's access to the whole machine. The safest way to use it is inside a
container or VM. Without `--yolo`, runs can stall on blocked commands; check the logs for denials,
and widen `CLAUDE_ALLOWED_TOOLS` if a needed command keeps being refused.

That's all. There's deliberately no adapter class hierarchy or config-driven command templates.
Adding a harness means writing one function and adding one `TOOLS` entry, plus a `format_event`
branch if its JSON event shapes differ from the existing two.

## claude

```text
claude -p PROMPT --output-format stream-json --verbose [--resume ID] [--model M]
       (--dangerously-skip-permissions | --permission-mode acceptEdits --allowedTools LIST)
```

- `stream-json` requires `--verbose`. The first event is `{"type":"system","subtype":"init","session_id":...}`.
- **Event shapes:**
  - `assistant` events contain `message.content[]` items of type `tool_use` (with `name` and
    `input`) or `text`.
  - Subagent events have a non-null `parent_tool_use_id`, and `--watch` indents them.
  - The final event is `result`, which carries `is_error`, `duration_ms` and `total_cost_usd`.
- **Permissions without `--yolo`:** `CLAUDE_ALLOWED_TOOLS` is passed as a single comma-separated
  `--allowedTools` value, so that the flag's list of values can't swallow later arguments. It
  covers file tools, `Agent`, `TodoWrite`, git, uv, make, python and common read-only shell commands.
  Any other command is denied, and the agent has to work around it.
- `--model` takes an alias (`opus`, `sonnet`, `haiku`, `fable`) or a full ID such as
  `claude-opus-5-5`. There's no command that lists models; inside an interactive session, `/model`
  shows the choices.
- Transcripts are also written to `~/.claude/projects/<cwd with / replaced by ->/<session>.jsonl`.
  These survive worktree removal and have been used to recover lost plans.

## opencode

```text
opencode run --format json [--session ID] [--model provider/model[#variant]] [--auto] PROMPT
```

- **Event shapes:** `--format json` prints one event per line, and each event carries `sessionID`.
  - `tool_use` events have `part.tool` and `part.state.input`.
  - `text` events have `part.text`.
  - `step_start` and `step_finish` events wrap each model turn.
- **`--auto` is set only with `--yolo`.** Otherwise opencode uses your own permission config.
- **Models:** `opencode models` lists models for the providers you've connected
  (`opencode auth login`). With no provider, only opencode's free models are listed, and they can
  be rate-limited.
- **`opencode session list` and `opencode session export <id>`** recover a critic's work after its
  worktree is gone. The export contains the text of every tool call.

### opencode pitfalls (learned the hard way)

- **Don't pass a session ID the client made up.** `--session <id>` claims to create a session if
  the ID doesn't exist. Arbitrary UUIDs are rejected ("Expected a string starting with ses").
  `ses_`-prefixed made-up IDs get past that check, but the free service then rejects them with a
  **misleading** "Free usage limit reached" error. Calls without `--session`, or with an ID that
  opencode issued, work. That's why every harness lets the tool assign the session ID and the
  script reads it from the output.
- **Some failures exit 0.** The session-ID validation error above exited 0. The pipeline therefore
  checks that each step actually wrote its file, rather than trusting the exit code alone.
- **Real failures show as plain text in the log** (not JSON), e.g.
  `Error: Free usage limit reached…`. `format_event` passes non-JSON lines through so they show up
  in `--watch`.

## Adding a harness: checklist

1. Write `<name>_cmd` following the contract, and add it to `TOOLS`. `--plan`/`--critique`/
   `--implement` validation and the help text pick it up automatically.
2. Make sure its JSON output includes the session ID in a form `SESSION_ID_RE` matches, or widen
   the regex.
3. Add `format_event` branches for its tool-call and text events.
4. Add unit tests for the command and `format_event`, using captured real output, in
   `tests/test_units.py`.
5. Run it for real with two cheap calls: start a session, read its ID from the output, resume with
   that ID, and check the second call remembers something from the first. Then do one real run
   with `--rounds 1`.
