"""Ralph Wiggum Loop — persistent agentic control loop for multi-step tasks.

The loop runs a step function repeatedly until one of three conditions:
  1. The step output contains <promise>TASK_COMPLETE</promise>   ← explicit done signal
  2. A file matching the task_id appears in Done/               ← pipeline done
  3. max_iterations is reached                                  ← safety cap

Named after the Claude Code "Ralph Wiggum" agentic loop pattern where the
agent keeps going until it's genuinely done — not just until it gets bored.

Usage (programmatic):
    from ralph_loop import RalphLoop, COMPLETE_TOKEN, run_loop

    # Wrap any step function in the loop
    def my_step() -> str:
        result = do_something()
        if result.complete:
            return COMPLETE_TOKEN          # signal done
        return f"Progress: {result.status}"

    loop_result = run_loop(
        task_id="abc12345",
        step_fn=my_step,
        label="Invoice Pipeline",
        max_iterations=10,
    )

    if loop_result.success:
        print(f"Done in {loop_result.iterations} iteration(s)")
    else:
        print(f"Stopped: {loop_result.reason}")

Usage (CLI):
    python ralph_loop.py --help
    python ralph_loop.py --task-id abc123 --max-iterations 5 --poll-interval 1

The CLI mode is a smoke-test / demo. For production use, call run_loop()
from Python or invoke /ralph-loop from the Claude Code CLI.
"""

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from config import DONE_DIR, QUARANTINE_DIR
from logger import log_action

logger = logging.getLogger("ralph_loop")


# ── Public constants ──────────────────────────────────────────────────────────

COMPLETE_TOKEN = "<promise>TASK_COMPLETE</promise>"

_DEFAULT_MAX_ITERATIONS = 10
_DEFAULT_POLL_INTERVAL  = 2.0   # seconds between iterations when not done


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class LoopResult:
    """Returned by RalphLoop.run() describing how and why the loop ended."""

    success:    bool        # True  → task completed (token or done_dir)
    iterations: int         # How many iterations were executed
    reason:     str         # 'token' | 'done_dir' | 'max_iterations' | 'quarantined'
    task_id:    str = ""
    outputs:    list[str] = field(default_factory=list)   # one entry per iteration

    def __str__(self) -> str:
        status = "COMPLETE" if self.success else "INCOMPLETE"
        return (
            f"[{status}] task={self.task_id!r} "
            f"after {self.iterations} iteration(s) — reason={self.reason!r}"
        )


# ── Core loop ─────────────────────────────────────────────────────────────────

class RalphLoop:
    """Persistent agentic loop for multi-step task execution.

    Designed for:
      - CEO briefing narrative generation (4 sequential Claude CLI calls)
      - Multi-step MCP pipelines (invoice → HITL → post)
      - Any workflow that may need several passes or retries to complete

    Completion is detected by either an explicit COMPLETE_TOKEN in the step
    output, or by the task file appearing in the Done/ directory.
    """

    def __init__(
        self,
        task_id: str,
        *,
        label:          str   = "",
        max_iterations: int   = _DEFAULT_MAX_ITERATIONS,
        poll_interval:  float = _DEFAULT_POLL_INTERVAL,
    ):
        self.task_id       = task_id
        self.label         = label or task_id
        self.max_iterations = max_iterations
        self.poll_interval  = poll_interval

    def run(self, step_fn: Callable[[], Any]) -> LoopResult:
        """Iterate *step_fn* until completion or the safety cap.

        *step_fn* is a zero-argument callable.  Its return value is converted
        to a string and scanned for COMPLETE_TOKEN.  Exceptions inside step_fn
        are caught, logged, and the loop continues — the loop itself never
        raises.

        Returns:
            LoopResult with success, iteration count, and stop reason.
        """
        logger.info(
            "[Ralph Loop] Starting: label=%r  task=%r  max=%d",
            self.label, self.task_id, self.max_iterations,
        )
        log_action(
            "ralph_loop_start", "pending", self.task_id,
            f"Loop started — {self.label} (max_iterations={self.max_iterations})",
            actor="orchestrator",
        )

        outputs: list[str] = []

        for iteration in range(1, self.max_iterations + 1):
            logger.info(
                "[Ralph Loop] %r — iteration %d / %d",
                self.label, iteration, self.max_iterations,
            )

            # ── Execute one step ─────────────────────────────────────────
            try:
                raw    = step_fn()
                output = str(raw) if raw is not None else ""
            except Exception as exc:
                output = f"[error: {exc}]"
                logger.warning(
                    "[Ralph Loop] Step raised on iteration %d: %s", iteration, exc
                )

            outputs.append(output)

            # ── Check completion conditions (in priority order) ──────────

            # 1. Explicit TASK_COMPLETE token
            if COMPLETE_TOKEN in output:
                logger.info(
                    "[Ralph Loop] TASK_COMPLETE token detected — %r done", self.label
                )
                return self._finish(True, iteration, "token", outputs)

            # 2. Task file appeared in Done/
            if self._in_done():
                logger.info(
                    "[Ralph Loop] Task %r found in Done/ — complete", self.task_id
                )
                return self._finish(True, iteration, "done_dir", outputs)

            # 3. Task was quarantined (terminal failure, stop immediately)
            if self._in_quarantine():
                logger.warning(
                    "[Ralph Loop] Task %r quarantined — halting loop", self.task_id
                )
                return self._finish(False, iteration, "quarantined", outputs)

            # ── Not done yet ─────────────────────────────────────────────
            if iteration < self.max_iterations:
                logger.debug(
                    "[Ralph Loop] Waiting %.1fs before iteration %d",
                    self.poll_interval, iteration + 1,
                )
                time.sleep(self.poll_interval)

        # Safety cap reached
        logger.warning(
            "[Ralph Loop] %r hit max_iterations=%d without completing",
            self.label, self.max_iterations,
        )
        return self._finish(False, self.max_iterations, "max_iterations", outputs)

    # ── Internal helpers ──────────────────────────────────────────────────

    def _in_done(self) -> bool:
        """Return True if any Done/ file name contains the task_id."""
        if not DONE_DIR.exists():
            return False
        return any(self.task_id in p.name for p in DONE_DIR.iterdir())

    def _in_quarantine(self) -> bool:
        """Return True if task has been quarantined (terminal failure)."""
        if not QUARANTINE_DIR.exists():
            return False
        return any(self.task_id in p.name for p in QUARANTINE_DIR.iterdir())

    def _finish(
        self,
        success:    bool,
        iterations: int,
        reason:     str,
        outputs:    list[str],
    ) -> LoopResult:
        result = LoopResult(
            success=success, iterations=iterations,
            reason=reason, task_id=self.task_id, outputs=outputs,
        )
        log_action(
            "ralph_loop_complete",
            "success" if success else "failed",
            self.task_id,
            f"{self.label} — {reason} after {iterations} iteration(s)",
            actor="orchestrator",
        )
        logger.info("[Ralph Loop] %s", result)
        return result


# ── Convenience wrapper ───────────────────────────────────────────────────────

def run_loop(
    task_id:    str,
    step_fn:    Callable[[], Any],
    *,
    label:          str   = "",
    max_iterations: int   = _DEFAULT_MAX_ITERATIONS,
    poll_interval:  float = _DEFAULT_POLL_INTERVAL,
) -> LoopResult:
    """Create a RalphLoop and run it in a single call.

    Args:
        task_id:        Task identifier — used for Done/ detection and logging.
        step_fn:        Zero-argument callable to iterate.
        label:          Human-readable name shown in log messages.
        max_iterations: Safety cap (default 10).
        poll_interval:  Wait between iterations in seconds (default 2).

    Returns:
        LoopResult describing how the loop ended.

    Example::

        from ralph_loop import run_loop, COMPLETE_TOKEN

        result = run_loop(
            "weekly-audit",
            lambda: run_audit_step(),   # returns COMPLETE_TOKEN when done
            label="CEO Briefing",
            max_iterations=5,
        )
    """
    return RalphLoop(
        task_id,
        label=label,
        max_iterations=max_iterations,
        poll_interval=poll_interval,
    ).run(step_fn)


# ── CLI smoke-test / demo ─────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description=(
            "Ralph Wiggum Loop — run a demo agentic loop.\n"
            "In production, import run_loop() or invoke /ralph-loop from Claude Code."
        )
    )
    parser.add_argument(
        "--task-id", default="demo-task",
        help="Task identifier for Done/ detection (default: demo-task)"
    )
    parser.add_argument(
        "--max-iterations", type=int, default=5,
        help="Maximum loop iterations before giving up (default: 5)"
    )
    parser.add_argument(
        "--poll-interval", type=float, default=0.0,
        help="Seconds to wait between iterations (default: 0 for demo speed)"
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    print(f"\nDemo: Ralph Wiggum Loop (task_id={args.task_id!r})")
    print(f"  max_iterations={args.max_iterations}, COMPLETE_TOKEN at iteration 3\n")

    call_count = 0

    def demo_step() -> str:
        global call_count
        call_count += 1
        print(f"  step_fn() called (iteration {call_count})")
        if call_count >= 3:
            print("  -> Emitting COMPLETE_TOKEN")
            return COMPLETE_TOKEN
        return f"Still working... step {call_count}"

    result = run_loop(
        args.task_id,
        demo_step,
        label="Demo Task",
        max_iterations=args.max_iterations,
        poll_interval=args.poll_interval,
    )

    print(f"\nResult: {result}")
    sys.exit(0 if result.success else 1)
