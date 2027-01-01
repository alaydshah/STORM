"""Run-scoped stop and Linux terminal cleanup for the PaperBench agent server."""

import ctypes
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import signal
import threading
import time


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    session: int
    start: int
    state: str


def process_info(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return Process(pid, int(fields[1]), int(fields[3]), int(fields[19]), fields[0])
    except (FileNotFoundError, ProcessLookupError):
        return None


def live_owned_processes(root, previously_seen):
    current_root = process_info(root.pid)
    if current_root and current_root.start != root.start:
        raise RuntimeError("Terminal session PID was reused")
    processes = [
        entry for path in Path("/proc").iterdir()
        if path.name.isdecimal() and (entry := process_info(int(path.name))) is not None
    ]
    owned = {p.pid: p.start for p in processes if p.session == root.pid}
    owned.update({
        p.pid: p.start for p in processes if previously_seen.get(p.pid) == p.start
    })
    owned[root.pid] = root.start
    while True:
        descendants = {
            p.pid: p.start for p in processes if p.parent in owned and p.pid not in owned
        }
        if not descendants:
            break
        owned.update(descendants)
    previously_seen.update(owned)
    return [
        p for p in processes
        if p.pid != root.pid and owned.get(p.pid) == p.start and p.state not in {"Z", "X"}
    ]


def open_pidfd(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    # Python in the agent image was built without this wrapper. Debian's
    # glibc still exposes the PID-safe Linux API.
    function = ctypes.CDLL(None, use_errno=True).pidfd_open
    function.argtypes = (ctypes.c_int, ctypes.c_uint)
    function.restype = ctypes.c_int
    result = function(pid, 0)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def send_pidfd_signal(handle, sig):
    if hasattr(signal, "pidfd_send_signal"):
        signal.pidfd_send_signal(handle, sig)
        return
    function = ctypes.CDLL(None, use_errno=True).pidfd_send_signal
    function.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint)
    function.restype = ctypes.c_int
    if function(handle, int(sig), None, 0) < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def signal_process(process, sig):
    try:
        handle = open_pidfd(process.pid)
    except OSError as error:
        if error.errno == errno.ESRCH:
            return
        raise
    try:
        current = process_info(process.pid)
        if current and current.start == process.start:
            send_pidfd_signal(handle, sig)
    except OSError as error:
        if error.errno != errno.ESRCH:
            raise
    finally:
        os.close(handle)


class TerminalCleanup:
    """Track one terminal session without signalling its shell or other workers."""

    def __init__(self, terminal):
        self.terminal = terminal
        pid = terminal.paperbench_shell_pid()
        self.root = process_info(pid)
        if self.root is None or self.root.pid != self.root.session:
            raise RuntimeError("Cannot verify a private terminal session")
        self.seen = {}
        self._lock = threading.Lock()

    def observe(self):
        # Remember current descendants in case a tool starts a separate session.
        with self._lock:
            live_owned_processes(self.root, self.seen)

    def stop(self):
        with self._lock:
            for sig, grace in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 2.0)):
                deadline = time.monotonic() + grace
                while live := live_owned_processes(self.root, self.seen):
                    for child in live:
                        signal_process(child, sig)
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
                else:
                    return
            if live_owned_processes(self.root, self.seen):
                raise RuntimeError("Terminal processes did not stop")


class RunStop:
    """Owned by one server run; setting the flag never acquires conversation state."""

    def __init__(self):
        self.requested = threading.Event()
        self._lock = threading.Lock()
        self._terminals = {}
        self.cleanup_error = None

    def terminal(self, terminal):
        with self._lock:
            if terminal not in self._terminals:
                self._terminals[terminal] = TerminalCleanup(terminal)
            return self._terminals[terminal]

    def cleanup(self):
        if not self.requested.is_set():
            return
        with self._lock:
            terminals = tuple(self._terminals.values())
        for terminal in terminals:
            try:
                terminal.stop()
            except Exception as error:
                self.cleanup_error = str(error)
