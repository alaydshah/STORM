"""Explicit experiment settings and bounded remote-worker cleanup."""
import os
import threading
import time


def runtime_settings():
    def integer(name, default, minimum=1):
        value = int(os.getenv(name, str(default)))
        if value < minimum:
            raise ValueError(f"{name} must be >= {minimum}")
        return value

    def boolean(name, default):
        value = os.getenv(name, default)
        if value not in {"0", "1"}:
            raise ValueError(f"{name} must be 0 or 1")
        return value == "1"

    settings = {
        "schema_version": 1,
        "strict_token_counting": True,
        "temperature": optional_float("STORM_TEMPERATURE"),
        "top_p": optional_float("STORM_TOP_P"),
        "top_k": int(os.environ["STORM_TOP_K"]) if os.getenv("STORM_TOP_K") else None,
        "timeout": integer("STORM_LLM_TIMEOUT", 300),
        "num_retries": integer("STORM_LLM_RETRIES", 5, 0),
        "custom_tokenizer": os.getenv("STORM_TOKENIZER") or None,
        "autotitle": boolean("STORM_AUTOTITLE", "0"),
        "conflict_mode": os.getenv("STORM_CONFLICT_MODE", "brief"),
        "count_condensation_as_work": boolean("STORM_COUNT_CONDENSATION_AS_WORK", "0"),
        "max_condensation_steps_per_run": integer("STORM_MAX_CONDENSATIONS", 32),
        "max_consecutive_condensation_steps": integer("STORM_MAX_CONSECUTIVE_CONDENSATIONS", 4),
        "worker_wait_timeout": integer("STORM_WORKER_WAIT_TIMEOUT", 3600),
        "worker_stop_timeout": integer("STORM_WORKER_STOP_TIMEOUT", 60),
    }
    if settings["conflict_mode"] not in {"brief", "diff", "full"}:
        raise ValueError("STORM_CONFLICT_MODE must be brief, diff or full")
    if settings["temperature"] is not None and settings["temperature"] < 0:
        raise ValueError("temperature must be nonnegative")
    if settings["top_p"] is not None and not 0 < settings["top_p"] <= 1:
        raise ValueError("top_p must be in (0, 1]")
    if settings["top_k"] is not None and settings["top_k"] < 0:
        raise ValueError("top_k must be nonnegative")
    return settings


def optional_float(name):
    import math
    raw = os.getenv(name)
    if not raw:
        return None
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def agent_budget_settings():
    settings = runtime_settings()
    return {key: settings[key] for key in (
        "count_condensation_as_work", "max_condensation_steps_per_run",
        "max_consecutive_condensation_steps")}


def stop_remote_worker(conversation, timeout):
    """Require acknowledgement of a stopped state before manager work resumes.

    Bound each SDK control-plane call by the same stop deadline. The SDK's own
    HTTP timeout can be much longer than this deadline. An unacknowledged call
    leaves the stop unconfirmed; it never licenses collection of worker edits.
    """
    deadline = time.monotonic() + timeout

    def bounded_call(function):
        done = threading.Event()
        failure = []

        def invoke():
            try:
                function()
            except BaseException as exc:
                failure.append(exc)
            finally:
                done.set()

        # A blocked SDK socket cannot be killed safely from another thread.
        # The daemon is abandoned only when the caller aborts the workflow.
        threading.Thread(target=invoke, daemon=True).start()
        if not done.wait(max(0, deadline - time.monotonic())):
            raise RuntimeError("Remote worker stop was not confirmed")
        if failure:
            raise failure[0]

    bounded_call(conversation.pause)
    terminal = {"paused", "finished", "error", "stuck"}
    while True:
        state = conversation.state
        refresh = getattr(state, "refresh_from_server", None)
        if callable(refresh):
            # WebSocket state can lag or be disconnected after a client timeout.
            bounded_call(refresh)
        status = state.execution_status
        value = str(getattr(status, "value", status)).lower()
        if value in terminal:
            reconcile = getattr(getattr(state, "events", None), "reconcile", None)
            if callable(reconcile):
                bounded_call(reconcile)
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError("Remote worker stop was not confirmed")
        time.sleep(0.2)
