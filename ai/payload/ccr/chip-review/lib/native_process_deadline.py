"""Monotonic hard deadline for explicitly owned process groups, never review acceptance.

Independent of HTTP calls and receipt locks. No prompts, session recovery,
occupancy mutations, credentials or PID discovery. A caller must retain failed
evidence after a deadline; killed transport is not a completed native session.
"""
import copy
import math
import os
import signal
import subprocess
import threading
import time


class OwnedProcessDeadline:
    def __init__(self, deadline, processes):
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= 0:
            raise ValueError('Finite positive monotonic deadline required')
        self.deadline = deadline
        self.processes = tuple(processes)
        if not self.processes or len({p.pid for _, p in self.processes}) != len(self.processes):
            raise ValueError('Unique owned process handles required')
        for label, process in self.processes:
            if (not isinstance(label, str) or not label or not isinstance(process, subprocess.Popen)
                    or process.pid == os.getpid()):
                raise ValueError('Actual distinct owned process handles required')
            # No inherited foreground shell group may be targeted. Callers
            # create these exact Popen handles using start_new_session=True.
            if process.poll() is None and os.getpgid(process.pid) != process.pid:
                raise ValueError('Deadline requires a separate owned process group')
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.thread = None
        self.state = 'not_started'
        self.expired = False
        self.attempts = []
        self.fired_at = None

    def expire_if_due(self):
        with self.lock:
            if self.expired:
                return True
            if self.cancelled.is_set() or time.monotonic() < self.deadline:
                return False
            self.expired = True
            self.fired_at = time.monotonic()
            self.state = 'budget_expired'
            for label, process in self.processes:
                row = {'label': label, 'pid': process.pid, 'kill_sent': False}
                try:
                    if process.poll() is not None:
                        row['already_terminal'] = True
                    elif os.getpgid(process.pid) != process.pid:
                        row['error'] = 'owned_process_group_changed'
                    else:
                        # A soft termination followed by a grace interval would
                        # extend the explicitly capped model budget again.
                        os.killpg(process.pid, signal.SIGKILL)
                        row['kill_sent'] = True
                except ProcessLookupError:
                    row['already_terminal'] = True
                except OSError as error:
                    row['error'] = type(error).__name__
                self.attempts.append(row)
            return True

    def _run(self):
        try:
            while not self.cancelled.is_set():
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    self.expire_if_due()
                    break
                self.cancelled.wait(remaining)
        finally:
            self.finished.set()

    def start(self):
        with self.lock:
            if self.thread is not None:
                raise ValueError('Owned deadline starts once')
            self.state = 'running'
            self.thread = threading.Thread(target=self._run, name='ccr-owned-process-deadline', daemon=False)
            self.thread.start()
        return self

    def stop(self):
        if self.thread is None:
            raise ValueError('Owned deadline has not started')
        # Disarming late cannot erase an already exhausted authorization.
        self.expire_if_due()
        self.cancelled.set()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            raise ValueError('Owned deadline still active; cannot declare it stopped')
        with self.lock:
            if not self.expired:
                self.state = 'disarmed'
        return self.snapshot()

    def snapshot(self):
        with self.lock:
            return {'format': 'ccr-owned-process-deadline/v1', 'state': self.state,
                'expired': self.expired, 'deadline_monotonic': self.deadline,
                'fired_monotonic': self.fired_at,
                'scheduling_delay_seconds': max(0, self.fired_at-self.deadline) if self.fired_at else None,
                'process_actions': copy.deepcopy(self.attempts),
                'slot_release_authorized': False, 'technical_accepted': False}
