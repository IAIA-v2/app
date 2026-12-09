"""Canvis d'estat dels àudios que ocorren fora del pont (skills): es desen en una cua en disc ABANS d'avisar el pont.

Així una confirmació feta de viva veu no es perd si el pont està aturat o MQTT no hi és: el pont la llegeix en arrencar, en rebre
l'avís pel bus i cada hora, l'aplica (idempotent) i la publica per MQTT quan hi ha connexió.
"""
import json
import os
import time

PATH = os.path.expanduser("~/.local/state/iaia-bridge/audio-events.jsonl")


def push(ev, aid, ts=None, **extra):
    """ev: 'played' | 'confirm'. Escriptura en mode append (atòmica per a línies curtes)."""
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
    """Torna i buida la cua (primer el que hagués quedat a mitges d'una aturada). Una línia il·legible s'ignora."""
    work = PATH + ".work"
    out = _llegeix(work) if os.path.exists(work) else []
    try:
        os.replace(PATH, work)
    except FileNotFoundError:
        return out
    return out + _llegeix(work)
