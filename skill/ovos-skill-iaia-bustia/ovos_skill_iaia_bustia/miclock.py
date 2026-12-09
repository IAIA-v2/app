"""Candado de micròfon/altaveu compartit entre les skills d'IAIA (recordatoris, família, missatges de veu).

Un fitxer amb flock: funciona entre fils i entre processos, i l'alliberen el sistema operatiu si el procés mor
(no pot quedar «agafat» per sempre). Sempre amb temps màxim d'espera: mai bloqueja indefinidament.
Còpia idèntica a ovos_skill_iaia_recordatoris/miclock.py: si es canvia una, canvia l'altra.
"""
import contextlib
import fcntl
import os
import time

PATH = os.path.expanduser("~/.local/state/iaia-bridge/mic.lock")


@contextlib.contextmanager
def hold(timeout=60.0, cancel=None, poll=0.2):
    """Context manager. Dóna True si ha obtingut el candado i False si s'ha esgotat el temps (o s'ha cancel·lat)."""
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
