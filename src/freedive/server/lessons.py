"""Repeats a lesson (tasks/lessons.py) on the live screen, without the model.

Each step goes through the same dispatch as a planner's line: safety gate,
questions to the user, client acknowledgement. When a step's control is not on
the screen, the planner does that one step and the lesson goes on by itself.
"""

from __future__ import annotations

import asyncio

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..commands import Command, parse_line, quote
from ..tasks.lessons import Lesson, Step
from .dispatch import RECOVERY_HINTS

FIND_S = 6.0  # how long a step's control has to show up (a page loading)
STEP_S = 12.0  # what a step may take, for the whole lesson's time limit
MAX_REPAIRS = 3  # steps the planner may do in one lesson before it stops
CANNOT = "CANNOT"  # what the planner answers when the step is not possible


def _stopped(session, brain) -> bool:
    return bool(session.guard_tripped() or session.stopping or brain.killswitch.stopped)


async def _screen(session, brain):
    """The newest frame and the table read for it, or (None, None)."""
    frame = brain.ring.newest()
    if frame is None or brain.elements is None:
        return frame, None
    table = await brain.elements.wait_for(frame.seq, frame.width, frame.height, timeout=1.0, first=True)
    frame = brain.ring.newest()
    return frame, table if table and frame and table.fits(frame.width, frame.height) else None


async def _send(session, brain, index: int, line: str, frame, table) -> str:
    """Dispatch one line: "" when it ran, else why not."""
    cmd = parse_line(line, width=frame.width, height=frame.height, elements=table)
    if not isinstance(cmd, Command):
        return "bad_command"
    brain.table = table
    now = brain.clock.now()
    timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
    await brain._dispatch(cmd, timing, frame)
    if timing.extra.get("verdict") not in ("allow", "confirm"):
        return "denied"
    return str(timing.extra.get("error") or "")


async def _do(session, brain, index: int, step: Step) -> str:
    """Wait for the step's control and act on it. "" done, "missing" when it
    never showed up, else the reason it did not run."""
    end = asyncio.get_running_loop().time() + FIND_S
    while True:
        if _stopped(session, brain):
            return "stopped"
        frame, table = await _screen(session, brain)
        if frame is not None and (line := step.line(table)) is not None:
            error = await _send(session, brain, index, line, frame, table)
            if error != "stale_target":
                return error
            # The control moved between the table and the click: nothing was posted. Look again.
            brain = session.lesson_brain()
        left = end - asyncio.get_running_loop().time()
        if left <= 0 or step.action == "unclear":
            return "missing"
        seq = frame.seq if frame else 0
        await brain.ring.wait_for(lambda f, seq=seq: f.seq > seq, min(left, 1.0))


def repair_request(lesson: Lesson, i: int) -> str:
    """The planner's request for one step that could not be repeated as shown."""
    done = "; ".join(s.describe() for s in lesson.steps[max(0, i - 3) : i]) or "nothing yet"
    step = lesson.steps[i]
    text = f" with exactly this text: {quote(step.value)}" if step.action == "type" else ""
    after = f" The step after it is: {lesson.steps[i + 1].describe()}." if i + 1 < len(lesson.steps) else ""
    return (
        f"The user showed a task once and it is being repeated. Just done: {done}. "
        f"Now do ONLY the next step: {step.describe()}{text}. Its control was not found by name, so the screen may "
        f"look different: find the equivalent one.{after} Do not do the step after it. When this one step is done, "
        f'write done "ok". If it cannot be done on this screen, change nothing and write done "{CANNOT}: why".'
    )


async def run(session, lesson: Lesson) -> RunResult:
    result = await _run(session, lesson)
    session.planning._log(
        "run_done",
        status=result.status,
        summary=result.summary,
        error=result.error,
        turns=0,
        commands=result.commands,
    )
    return result


async def _run(session, lesson: Lesson) -> RunResult:
    brain = session.planning
    brain.task = lesson.name
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this lesson")
    app, repairs, total = "", 0, len(lesson.steps)
    for i, step in enumerate(lesson.steps):
        if _stopped(session, brain):
            return RunResult("stopped", commands=i)
        brain._log("lesson_step", n=i + 1, of=total, action=step.action, name=step.name)
        if step.app and step.app != app:
            # In app mode the client is bound to one app: nothing to bring forward.
            if session.mode == "drive":
                frame = brain.ring.newest()
                if error := await _send(session, brain, i, f"open {quote(step.app)}", frame, None):
                    return RunResult("stopped" if error == "denied" else "error", commands=i, error=f"lesson_app: {error}")
                await brain._settle()
            app = step.app
        error = await _do(session, brain, i, step)
        if error == "stopped" or error == "denied":
            return RunResult("stopped", "not allowed" if error == "denied" else "", commands=i)
        if error:
            if error not in ("missing", "bad_command") and error.split(":")[0].strip() not in RECOVERY_HINTS:
                # It may have reached the app: doing it again could do it twice.
                return RunResult("error", commands=i, error=f"lesson_lost: step {i + 1} of {total}: {error}")
            if repairs >= MAX_REPAIRS:
                return RunResult("error", commands=i, error=f"lesson_lost: step {i + 1} of {total}: {step.describe()}")
            repairs += 1
            brain._log("lesson_repair", n=i + 1, why=error)
            try:
                helper = session.planning = session.brain(planning=True)
            except Exception as exc:  # no key or no CLI: the lesson works without the model, the repair does not
                return RunResult("error", commands=i, error=f"lesson_lost: step {i + 1} of {total}: {exc}")
            result = await helper.run(repair_request(lesson, i))
            if result.status != "done" or result.summary.strip().upper().startswith(CANNOT):
                why = result.error or result.summary or result.status
                status = "stopped" if result.status == "stopped" else "error"
                return RunResult(status, commands=i, error=f"lesson_lost: step {i + 1} of {total}: {why}")
            brain = session.planning = session.lesson_brain()
            brain.task = lesson.name
        elif not brain.cfg.dry_run:
            brain = session.planning
            await brain._settle()
    return RunResult("done", f"{total} of {total} steps", commands=total, timings=brain.timings)
