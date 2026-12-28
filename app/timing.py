"""Stage timings contain fixed labels and durations only."""

import logging
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import perf_counter
from uuid import uuid4

logger = logging.getLogger("app.processing")
_diagnostic_id = ContextVar("ami_diagnostic_id", default="none")
_progress = ContextVar("ami_progress", default=None)
_started = ContextVar("ami_started", default=0.0)


def mark_progress(**updates):
    state = _progress.get()
    if state is not None:
        state.update(updates)


def diagnostic_id():
    return _diagnostic_id.get()


@contextmanager
def diagnostic_scope(reference=None):
    if diagnostic_id() != "none":
        yield
        return
    token = _diagnostic_id.set(reference or uuid4().hex[:12])
    progress_token = _progress.set({"ticket_saved": False, "escalation_saved": False, "response_constructed": False})
    started_token = _started.set(perf_counter())
    try:
        yield
    finally:
        _started.reset(started_token)
        _progress.reset(progress_token)
        _diagnostic_id.reset(token)


def log_failure(stage, exc):
    """Log stack locations and types only, never exception text, source or locals."""
    frames = traceback.extract_tb(exc.__traceback__)
    selected = frames if len(frames) <= 12 else frames[:4] + frames[-8:]
    locations = ",".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in selected)
    status = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    state = _progress.get() or {}
    reason = getattr(exc, "kind", None)
    reason = reason if reason in {"step_limit", "empty_response", "ticket_action", "quota", "access", "model_request"} else "none"
    logger.error("diagnostic=%s stage=%s exception=%s http_status=%s frames=%s reason=%s elapsed_ms=%.1f "
                 "ticket_saved=%s escalation_saved=%s response_constructed=%s",
                 diagnostic_id(), stage, type(exc).__name__, status if isinstance(status, int) else "none", locations,
                 reason, (perf_counter() - _started.get()) * 1000 if _started.get() else 0,
                 state.get("ticket_saved", False), state.get("escalation_saved", False), state.get("response_constructed", False))


@contextmanager
def timed_stage(stage: str):
    start = perf_counter()
    outcome = "ok"
    try:
        yield
    except Exception as exc:
        outcome = "error"
        log_failure(stage, exc)
        raise
    finally:
        logger.info("stage=%s elapsed_ms=%.1f outcome=%s", stage, (perf_counter() - start) * 1000, outcome)
