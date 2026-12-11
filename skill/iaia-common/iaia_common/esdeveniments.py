"""Audio state changes that happen outside the bridge (skills): they are stored in an on-disk queue BEFORE notifying the bridge.

So a spoken confirmation is not lost if the bridge is stopped or MQTT is down: the bridge reads it on startup, on receiving
the bus notice and every hour, applies it (idempotent) and publishes it over MQTT when there is a connection."""
import json
import os
import time

PATH = os.path.expanduser("~/.local/state/iaia-bridge/audio-events.jsonl")


def push(ev, aid, ts=None, **extra):
    """ev: 'played' | 'confirm'. Append-mode write (atomic for short lines)."""
    os.makedirs(os.path.dirname(PATH), mode=0o700, exist_ok=True)
    line = json.dumps({"ev": ev, "id": aid, "ts": int(ts or time.time()), **extra}) + "\n"
    fd = os.open(PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def _llegeix(path):
    out = []
    try:
        with open(path) as f:
            for l in f:
                try:
                    out.append(json.loads(l))
                except ValueError:
                    pass
        os.remove(path)
    except OSError:
        pass
    return out


def drain():
    """Returns and empties the queue (first what was left half-done by a stop). An unreadable line is ignored."""
    work = PATH + ".work"
    out = _llegeix(work) if os.path.exists(work) else []
    try:
        os.replace(PATH, work)
    except FileNotFoundError:
        return out
    return out + _llegeix(work)
