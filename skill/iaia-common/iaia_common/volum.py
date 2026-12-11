"""IAIA general volume: ONE value (0-100 %) stored on the Pi and applied to ALL IAIA playbacks.

Independent of the voice system (Piper, Matxa, Moshi...): it only decides the gain of each sound type; whoever plays
(pw-play) applies it to its own stream. The system speaker (PipeWire) and the microphone are NEVER touched.

Scale: 50 % = the previous "normal" level (voice 0.50, family audio 0.30, alert sound 0.22). Linear relative to 50 %.
Safety: each class has a ceiling (never louder than that) and a floor (0 % does not leave IAIA mute: so it can always be recovered
by voice or from the app; alerts are never silenced).
Reversal: deleting ~/.local/share/iaia-volum/ returns to the previous fixed values (50 %)."""
import contextlib
import fcntl
import json
import os
import time

DIR = os.path.expanduser("~/.local/share/iaia-volum")
PATH = os.path.join(DIR, "volum.json")
LOCK = os.path.join(DIR, ".lock")
DEFAULT = 50
STEP = 10

# class: (gain at 50 %, ceiling, floor)
CLASSES = {
    "veu": (0.50, 0.90, 0.05),     # IAIA voice, answers, text messages, calls, timers and OVOS signals
    "audio": (0.30, 0.55, 0.04),   # original audio from a family member (lower than IAIA's voice so it is not excessive)
    "avis": (0.22, 0.45, 0.12),    # reminder sound: high floor, cannot be muted by accident
    "senyal": (0.50, 0.75, 0.10),  # recording tap and other short signals
}


def clamp(p):
    try:
        p = int(round(float(p)))
    except (TypeError, ValueError):
        return DEFAULT
    return max(0, min(100, p))


def _read():
    try:
        with open(PATH) as f:
            d = json.load(f)
        return {"pct": clamp(d.get("pct", DEFAULT)), "rev": int(d.get("rev", 0)), "t": int(d.get("t", 0)), "by": str(d.get("by", ""))}
    except Exception:
        return {"pct": DEFAULT, "rev": 0, "t": 0, "by": ""}


def get():
    """Real current value (if the file does not exist or is unreadable: 50 %, the normal one)."""
    return _read()


def pct():
    return _read()["pct"]


@contextlib.contextmanager
def _lock():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _store(new, by, cur):
    """Writes the new state. The caller must hold the lock."""
    st = {"pct": clamp(new), "rev": cur["rev"] + 1, "t": int(time.time()), "by": str(by)[:30]}
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, PATH)
    return st


def set_pct(new, by=""):
    """Stores atomically and persistently. Returns the resulting state (it is only "applied" when this returns)."""
    with _lock():
        return _store(new, by, _read())


def change(delta=STEP, by=""):
    """Relative to the value the Pi has right now (not to what each app sees): avoids conflicts between family members.
    Read and write happen under the same lock, so concurrent changes are never lost."""
    with _lock():
        cur = _read()
        return _store(cur["pct"] + int(delta), by, cur)


def reset(by=""):
    return set_pct(DEFAULT, by)


def gain(cls="veu", percent=None):
    """Linear gain (what must be passed to pw-play --volume) for a sound class."""
    base, cap, floor = CLASSES.get(cls, CLASSES["veu"])
    p = pct() if percent is None else clamp(percent)
    return round(max(floor, min(cap, base * p / 50.0)), 3)


WORDS = {0: "zero", 10: "deu", 20: "vint", 30: "trenta", 40: "quaranta", 50: "cinquanta", 60: "seixanta", 70: "setanta",
         80: "vuitanta", 90: "noranta", 100: "cent"}
UNITS = ["", "un", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou"]


def words(p):
    """Percentage in words (to say it properly aloud: "setanta", "vint-i-cinc")."""
    p = clamp(p)
    if p in WORDS:
        return WORDS[p]
    d, u = (p // 10) * 10, p % 10
    if p < 10:
        return UNITS[p]
    if p < 20:
        return ["onze", "dotze", "tretze", "catorze", "quinze", "setze", "disset", "divuit", "dinou"][p - 11]
    return WORDS[d] + ("-i-" if d == 20 else "-") + UNITS[u]
