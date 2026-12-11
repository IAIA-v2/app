"""Microphone/speaker lock shared between the IAIA skills (reminders, family, voice messages).

A file with flock: works across threads and processes, and the operating system releases it if the process dies
(it cannot stay "held" forever). Always with a maximum wait time: it never blocks indefinitely.
Identical copy of the other skills' miclock.py (bustia, familia, recordatoris): if you change one, change the others."""
import contextlib
import fcntl
import os
import time

PATH = os.path.expanduser("~/.local/state/iaia-bridge/mic.lock")


@contextlib.contextmanager
def hold(timeout=60.0, cancel=None, poll=0.2):
    """Context manager. Gives True if the lock was obtained and False if time ran out (or it was cancelled)."""
    os.makedirs(os.path.dirname(PATH), mode=0o700, exist_ok=True)
    fd = os.open(PATH, os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        end = time.time() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.time() >= end or (cancel is not None and cancel.is_set()):
                    break
                time.sleep(poll)
        yield got
    finally:
        if got:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
