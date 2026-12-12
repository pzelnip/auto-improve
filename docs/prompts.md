# Prompts, focus and verdicts

All prompts are module-level constants in `auto_improve.py`, written so that any harness can follow
them. `Run.fmt(template, extra)` builds each prompt in this order:

1. `PREAMBLE`, with `{branch}` filled in.
2. The template, with `{plan}`, `{critique}` and `{notes}` filled in. These are paths relative to
   the worktree root, like `.auto-improve/<id>/improvements-<id>.md`. `{max_improvements}` is
   `--max-improvements` (default 5).
3. `extra`, if given. This is how `--focus` guidance is added.

## Which prompt each step gets

| Step | Template | Session |
|---|---|---|
| plan | `PLAN_PROMPT` (+ `FOCUS_PLAN` if `--focus`) | new planner session |
| critique, round 1 | `CRITIQUE_PROMPT` (+ `FOCUS_CRITIQUE` if `--focus`) | new critic session |
| critique, rounds 2+ | `RECRITIQUE_PROMPT` | resumes the critic |
| revise | `REVISE_PROMPT` | resumes the planner |
| implement | `IMPLEMENT_PROMPT` | new session |
| retry of plan, critique or revise | `RETRY_PROMPT` | resumes that step's session |

## Why the prompts say what they say

- **`PREAMBLE`:** this tells the agent that nobody can answer it and that it should never ask for
  confirmation. Without it, agents wait for approval that never comes, or ask questions, and the
  run stalls. Some users' global agent instructions say "check `git status` and ask before starting
  work", and the preamble overrides that. It also says the tree is clean apart from ignored files,
  which is true after `--setup` has copied things like `.env`.
- **`PLAN_PROMPT` is deliberately generic** ("Examine this project. Identify areas of improvement.")
  so runs explore freely. It asks for numbered sections with rationale, files touched and how to
  verify each item, because the implementer works from exactly that.
- **`--max-improvements` caps the numbered sections** (default 5), because unbounded plans ran to
  20+ items, too many to review. The planner may still consider anything, but ranks by value,
  keeps the top N in priority order, and lists the rest one line each under "Deferred". The cap is
  enforced by the prompts, not by parsing the plan:
  - `CRITIQUE_PROMPT` tells the critic about the cap and asks it to name swaps where a deferred
    item beats a numbered one, rather than just asking for more.
  - `REVISE_PROMPT` says to stay within the cap, deferring a lower-priority item to make room.
  - `IMPLEMENT_PROMPT` says to implement only the numbered items and skip "Deferred".
- **"Do not change any other files"** appears in every plan and critique prompt, so that only the
  implementer changes code.
- **Critique prompts must end with a verdict line.** `parse_verdict` is forgiving: it takes the last
  match, ignores case and allows surrounding markdown. A missing verdict counts as REVISE, the safe
  default, and `--rounds` still limits the cycles.
- **`REVISE_PROMPT` asks for a "Rejected feedback" section.** This stops the planner accepting
  every point, and records where the two models disagreed. That's often the most useful thing to
  read when reviewing a run.
- **`RECRITIQUE_PROMPT` says to write the file, and that the reply isn't read.** "Overwrite
  {critique} with your updated critique" was read by one opencode critic as permission to answer
  in chat; the first-round prompt, which says "write", never had that problem.
- **`RETRY_PROMPT` says a chat reply is discarded.** It's sent once, by resuming the session,
  when a plan, critique or revise step leaves its file missing or unchanged. The case that prompted
  it: an opencode critic did the round-2 review but put the whole critique in its final message
  instead of overwriting the file. The prompt names the file and says to use a file-writing tool,
  because "your reply is lost" is the part the agent got wrong.
- **`IMPLEMENT_PROMPT`:**
  - One isolated commit per improvement, so unwanted items are easy to drop.
  - Run the tests before each commit.
  - Subagents may parallelize, but the main agent makes every commit, because parallel commits in
    one worktree tangle.
  - Never commit `.auto-improve/`. The folder is also git-ignored as a backstop.
  - Record dropped items in the notes file.
  - Leave the tree clean. If it isn't, `finish` keeps the worktree.

## `--focus`

`--focus TEXT` or `--focus @FILE` adds the user's guidance to the prompts; it never replaces them.
The flow:

1. **`read_focus`** (called in `Run.__post_init__`):
   - Reads the file if the value starts with `@`, resolving a relative path against the directory
     the command was run from.
   - Strips whitespace.
   - Rejects empty guidance, and guidance containing `<guidance>` or `</guidance>`, since those
     tags delimit it in the prompt.
2. **`expand_placeholders`:** replaces `${NAME}` placeholders and rejects unknown names.
3. **The result is stored in `Run.focus`.** It's appended between `<guidance>` tags to the plan
   prompt (`FOCUS_PLAN`) and the round-1 critique prompt (`FOCUS_CRITIQUE`).
   - The critic is asked to flag drift away from the guidance, and not to mark the plan down for
     leaving out areas the guidance excludes.
   - Revise and re-critique calls resume sessions that already have the guidance, so it isn't
     repeated. The implementer works from the plan, which already reflects it.
4. **It's recorded** in the final commit message body under `Focus:`, and printed at the start and
   end of the run.

### Placeholders

Only the braced form `${NAME}` is recognised (`PLACEHOLDER_RE`). A bare `$NAME` is never touched,
so text like `$HOME` survives. Literal `{braces}` are safe too, because the guidance is inserted as
a `str.format` *value*, never as a template.

All placeholders are defined in one registry:

```python
PLACEHOLDERS: dict[str, tuple[str, Callable[[Run], str]]] = {
    "PROJECT_ROOT": ("root of the run's worktree (where the agents work)", lambda r: str(r.worktree)),
    ...
}
```

Expansion, the unknown-placeholder error and the `--help` epilog (`placeholder_help`) all read
from it. **To add a placeholder, add one entry; nothing else needs to change.**
`test_new_placeholder_needs_only_a_table_entry` checks this stays true.

`${PROJECT_ROOT}` is the **worktree** root, not the user's original checkout, because the agents
work in the worktree. Pointing them at the original checkout would send them to the wrong copy of
the code.
