---
skill_name: ralph_loop
version: 1.0
tier: gold
trigger: any multi-step task | /ralph-loop slash command
description: >
  Persistent agentic control loop that keeps iterating a step function until
  the task is provably complete — either via an explicit TASK_COMPLETE token
  in the output, or by detecting the task file in the Done/ directory.
  Named after the "Ralph Wiggum" agentic loop pattern in Claude Code.
---

# Skill: Ralph Wiggum Loop

## Purpose

Enable **persistent autonomy** for multi-step tasks where a single pass is not
enough.  The loop handles:

- Claude CLI calls that timeout and need a retry
- Multi-phase pipelines: invoice → HITL → post → Done/
- Narrative generation where individual sections may fail and need re-tries
- Any workflow with an uncertain number of steps

## Module

`ralph_loop.py` — two public entry points:

| Symbol | Signature | Use |
|--------|-----------|-----|
| `COMPLETE_TOKEN` | `str` constant | Embed in step output to signal done |
| `run_loop()` | `(task_id, step_fn, *, label, max_iterations=10, poll_interval=2)` | Run loop, get LoopResult |
| `RalphLoop` | class | Stateful loop object (advanced use) |

---

## Completion Conditions (in priority order)

| # | Condition | Reason string |
|---|-----------|---------------|
| 1 | `<promise>TASK_COMPLETE</promise>` in step output | `"token"` |
| 2 | Any file in `Done/` whose name contains the `task_id` | `"done_dir"` |
| 3 | Any file in `Quarantine/` whose name contains the `task_id` | `"quarantined"` |
| 4 | `max_iterations` reached | `"max_iterations"` |

Conditions 1–3 are checked after **every** iteration before sleeping.

---

## LoopResult

```python
@dataclass
class LoopResult:
    success:    bool        # True if reason is 'token' or 'done_dir'
    iterations: int         # How many iterations ran
    reason:     str         # 'token' | 'done_dir' | 'quarantined' | 'max_iterations'
    task_id:    str
    outputs:    list[str]   # str(step_fn()) for each iteration
```

---

## COMPLETE_TOKEN

```python
COMPLETE_TOKEN = "<promise>TASK_COMPLETE</promise>"
```

Embed this in the **return value** of your `step_fn` to signal that the task
is done.  The token can appear anywhere in the string — the loop scans for it.

```python
from ralph_loop import COMPLETE_TOKEN

def my_step() -> str:
    result = do_the_work()
    if result.is_done:
        return COMPLETE_TOKEN          # loop stops here
    return f"Progress: {result.status}"
```

---

## Quick Start

```python
from ralph_loop import run_loop, COMPLETE_TOKEN

attempts = 0

def my_step() -> str:
    global attempts
    attempts += 1
    result = call_external_api()         # may fail or be incomplete
    if result.fully_complete:
        return COMPLETE_TOKEN
    return f"Still pending: {result.status}"

loop_result = run_loop(
    task_id="abc12345",                 # used for Done/ detection + logging
    step_fn=my_step,
    label="Invoice Pipeline",           # shown in log messages
    max_iterations=10,                  # safety cap
    poll_interval=2.0,                  # seconds between iterations
)

if loop_result.success:
    print(f"Done in {loop_result.iterations} iteration(s)")
else:
    print(f"Stopped: {loop_result.reason}")
```

---

## Skills That Use the Ralph Loop

| Skill / Module | Loop purpose |
|----------------|-------------|
| `audit_logic.generate_narrative()` | Retry failed Claude CLI narrative sections |
| `/ralph-loop` slash command | User-invoked multi-step task runner |

---

## Audit Log Entries

The loop writes two entries to `Logs/YYYY-MM-DD.json`:

### Start
```json
{
  "action_type":  "ralph_loop_start",
  "status":       "pending",
  "actor":        "orchestrator",
  "reference_id": "<task_id>",
  "details":      "Loop started — CEO Briefing Narrative (max_iterations=3)"
}
```

### Completion
```json
{
  "action_type":  "ralph_loop_complete",
  "status":       "success",
  "actor":        "orchestrator",
  "reference_id": "<task_id>",
  "details":      "CEO Briefing Narrative — token after 2 iteration(s)"
}
```

Query loop entries:
```bash
python AI_Employee_Vault/logger.py --days 1 --action-type ralph_loop_complete
```

---

## Claude Code Slash Command

Invoke from the Claude Code terminal:

```
/ralph-loop "Process invoice for Acme Corp $1200 and post announcement on LinkedIn"
/ralph-loop "Generate CEO briefing for this week" --max-iterations 5
/ralph-loop "Retry all failed tasks from Quarantine/" --max-iterations 3
```

The `/ralph-loop` command (`.claude/commands/ralph-loop.md`) instructs Claude
to execute the task agenically, checking completion after each step, and
emitting `<promise>TASK_COMPLETE</promise>` when done.

---

## Integration Guide: Adding Ralph Loop to a New Skill

```python
from ralph_loop import run_loop, COMPLETE_TOKEN

def run_my_skill(task_id: str, params: dict, max_iterations: int = 10) -> bool:
    """Wrap a multi-step skill in a Ralph Loop."""

    def step() -> str:
        # 1. Check if already done
        if check_done(task_id):
            return COMPLETE_TOKEN

        # 2. Do the next piece of work
        result = do_next_step(params)

        # 3. If complete, signal it
        if result.complete:
            return COMPLETE_TOKEN

        # 4. Otherwise describe progress (loop continues)
        return f"Pending: {result.pending_items}"

    loop_result = run_loop(
        task_id,
        step,
        label=f"MySkill:{task_id}",
        max_iterations=max_iterations,
    )
    return loop_result.success
```

### Rules for step_fn

1. **Idempotent** — safe to call multiple times without duplicating side effects
2. **Fast** — each iteration should complete in seconds; use `poll_interval` for pacing
3. **Returns string** — the return value is checked for COMPLETE_TOKEN; return something useful for debugging
4. **No raises** — the loop catches exceptions, but step_fn should handle its own errors gracefully

---

## Verification

```bash
# Run the built-in demo (completes on iteration 3)
python AI_Employee_Vault/ralph_loop.py

# Check loop audit entries
python AI_Employee_Vault/logger.py --days 1 --action-type ralph_loop_start
python AI_Employee_Vault/logger.py --days 1 --action-type ralph_loop_complete

# Invoke via Claude Code slash command
/ralph-loop "Create a test invoice for Demo Corp $250 and log it"
```

Expected demo output:
```
[INFO] [Ralph Loop] Starting: label='Demo Task'  task='demo-task'  max=5
  step_fn() called (iteration 1)
  step_fn() called (iteration 2)
  step_fn() called (iteration 3)
  -> Emitting COMPLETE_TOKEN
[INFO] [Ralph Loop] TASK_COMPLETE token detected — 'Demo Task' done
[INFO] [Ralph Loop] [COMPLETE] task='demo-task' after 3 iteration(s) — reason='token'

Result: [COMPLETE] task='demo-task' after 3 iteration(s) — reason='token'
```

---

## Configuration

| Parameter | Default | Description |
|-----------|---------|-------------|
| `max_iterations` | `10` | Safety cap — loop always terminates |
| `poll_interval` | `2.0 s` | Wait between iterations (use `0` in tests) |
| `COMPLETE_TOKEN` | see above | Embedded in step output to signal done |
