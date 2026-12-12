"""Stand-in for an agent harness in tests; costs nothing and runs in milliseconds.

Invoked as `fake_agent.py PROMPT [SESSION_ID]`. Prints claude-style stream-json
events (including a session ID, as real harnesses do) and does what each
pipeline prompt asks. It records the prompt it received in the plan/critique
files, so tests can assert on exactly what each step was sent.

Environment:
    FAKE_FAIL=plan|critique|revise|implement   exit 1 at that step, after printing a plain-text
                                                `Error: fake failure` with no trailing newline
    FAKE_VERDICT=none                           the critic leaves out its VERDICT line
    FAKE_SKIP=plan|critique|revise|implement   exit 0 at that step without doing its work
    FAKE_SKIP_ONCE=plan|critique|revise         as FAKE_SKIP, but do the work when asked again
    FAKE_LEAVE=staged                           after implementing, stage an uncommitted LEFTOVER file
    FAKE_LEAVE=switched|detached                after implementing, switch to branch `elsewhere` or detach HEAD
    FAKE_DELAY=SECONDS                          pause after each event (for --watch demos)
"""

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

prompt = sys.argv[1]
session = sys.argv[2] if len(sys.argv) > 2 else str(uuid.uuid4())
delay = float(os.environ.get("FAKE_DELAY", "0"))


def emit(**event: object) -> None:
    print(json.dumps(event), flush=True)
    time.sleep(delay)


def artifact(kind: str) -> Path:
    return Path(re.search(rf"\.auto-improve/\w+/{kind}-\w+\.md", prompt).group(0))


retry = "Your last step was meant to write" in prompt
if retry:
    kind = re.search(r"\.auto-improve/\w+/(\w+)-\w+\.md", prompt).group(1)
    step = "critique" if kind == "critique" else "revise" if artifact(kind).exists() else "plan"
elif "Examine this project" in prompt:
    step = "plan"
elif "Critique it" in prompt or "Re-examine" in prompt:
    step = "critique"
elif "Incorporate" in prompt:
    step = "revise"
else:
    step = "implement"

emit(type="system", subtype="init", session_id=session)
emit(type="assistant", message={"content": [
    {"type": "tool_use", "name": "Read", "input": {"file_path": "README.md"}},
]})

if os.environ.get("FAKE_FAIL") == step:
    emit(type="result", subtype="error_during_execution", is_error=True, result="fake failure")
    print("Error: fake failure", end="", flush=True)
    sys.exit(1)

if os.environ.get("FAKE_SKIP") == step or (os.environ.get("FAKE_SKIP_ONCE") == step and not retry):
    pass
elif step == "plan":
    artifact("improvements").write_text(f"## PLAN PROMPT\n{prompt}")
elif step == "critique":
    critique = artifact("critique")
    previous = critique.read_text() if critique.exists() else ""
    verdict = "NO_MAJOR_ISSUES" if previous else "REVISE"
    recorded, verdict_line = prompt, f"VERDICT: {verdict}\n"
    if os.environ.get("FAKE_VERDICT") == "none":
        # the prompt's own `VERDICT: ...` examples would otherwise be parsed as the verdict
        recorded, verdict_line = prompt.replace("VERDICT:", "VERDICT"), ""
    critique.write_text(f"{previous}## CRITIQUE PROMPT\n{recorded}\n{verdict_line}")
elif step == "revise":
    plan = artifact("improvements")
    plan.write_text(f"{plan.read_text()}\n## REVISE PROMPT\n{prompt}")
else:
    Path("NOTES").write_text("notes\n")
    subprocess.run(["git", "add", "NOTES"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add NOTES"], check=True)
    leave = os.environ.get("FAKE_LEAVE")
    if leave == "staged":
        Path("LEFTOVER").write_text("leftover\n")
        subprocess.run(["git", "add", "LEFTOVER"], check=True)
    elif leave == "switched":
        subprocess.run(["git", "switch", "-q", "-c", "elsewhere"], check=True)
    elif leave == "detached":
        subprocess.run(["git", "switch", "-q", "--detach"], check=True)

emit(type="assistant", message={"content": [{"type": "text", "text": f"Finished {step}."}]})
emit(type="result", subtype="success", is_error=False, duration_ms=1000, total_cost_usd=0.0)
