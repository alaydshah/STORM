"""Run identity, output isolation, and clocks shared by STORM entry points."""

import base64
import fcntl
import json
import os
import re
import time
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def resolve_run_id(run_id=None):
    run_id = run_id or os.environ.get("STORM_RUN_ID")
    if not run_id:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError("run_id may contain only letters, digits, dots, underscores and dashes")
    run_token(run_id)  # Reject oversized IDs before launching a model request.
    return run_id


def run_token(run_id):
    """Match the attribution middleware's unpadded URL-safe base64 protocol."""
    token = base64.urlsafe_b64encode(run_id.encode("utf-8")).decode("ascii").rstrip("=")
    if not token or len(token) > 256:
        raise ValueError("run_id must encode to between 1 and 256 base64 characters")
    return token


def request_headers(run_id, task_id=None):
    # Static identity is safe: the server assigns a fresh request ID for every
    # HTTP request, including retries. Never set a static X-Request-ID here.
    headers = {"X-Storm-Run-ID": run_token(run_id)}
    if task_id:
        headers["X-Storm-Task-ID"] = base64.urlsafe_b64encode(
            task_id.encode("utf-8")
        ).decode("ascii").rstrip("=")
    return headers


@contextmanager
def workspace_startup_lock():
    """Serialize host-local Docker build/start operations, not task execution.

    SDK dev workspaces export to one shared build cache and select a host port
    before Docker binds it. Keep the lock file: unlinking it can let a third
    process lock a new inode while another process still waits on the old one.
    """
    lock_path = Path(tempfile.gettempdir()) / f"storm-workspace-start-{os.getuid()}.lock"
    started = time.monotonic()
    with lock_path.open("a", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        acquired = time.monotonic()
        timing = {"setup_queue_seconds": acquired - started, "started_at_utc": utc_now()}
        try:
            yield timing
        finally:
            timing["startup_seconds"] = time.monotonic() - acquired
            timing["finished_at_utc"] = utc_now()
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def run_lifecycle(output_dir, run_id, task_id):
    """Atomically claim an output and persist timing, including failed runs.

    The identity file stays after completion or a crash: repeating an experiment
    requires a fresh output directory, so existing results cannot be overwritten.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if any((output_dir / name).exists() for name in ("outputs.jsonl", "report.json", "run_timing.json")):
        raise FileExistsError(f"STORM output contains an earlier run: {output_dir}")
    identity_path = output_dir / "run_identity.json"
    started_at = utc_now()
    started_monotonic = time.monotonic()
    identity = {
        "run_id": run_id,
        "run_token": run_token(run_id),
        "task_id": task_id,
        "pid": os.getpid(),
        "started_at_utc": started_at,
    }
    # O_EXCL also protects concurrent processes racing to claim the same path.
    try:
        with identity_path.open("x", encoding="utf-8") as stream:
            json.dump(identity, stream, indent=2)
            stream.write("\n")
    except FileExistsError as exc:
        raise FileExistsError(
            f"STORM output is already claimed: {output_dir}; use a unique run_id/output_dir"
        ) from exc
    status, error_type = "completed", None
    try:
        yield identity
    except BaseException as exc:
        status, error_type = "failed", type(exc).__name__
        raise
    finally:
        timing = {
            **identity,
            "finished_at_utc": utc_now(),
            "duration_seconds": time.monotonic() - started_monotonic,
            "duration_scope": "workflow including workspace startup lock wait, setup, inference, tests, and cleanup; excludes orchestration queue",
            "status": status,
            "error_type": error_type,
            "correctness_note": "Completion status is not test correctness; inspect report.json.",
        }
        startup_path = output_dir / "workspace_startup_timing.json"
        if startup_path.is_file():
            startup = json.loads(startup_path.read_text(encoding="utf-8"))
            timing["setup_queue_seconds"] = startup.get("setup_queue_seconds")
            timing["workspace_startup_seconds"] = startup.get("startup_seconds")
        timing_path = output_dir / "run_timing.json"
        timing_path.write_text(json.dumps(timing, indent=2) + "\n", encoding="utf-8")
