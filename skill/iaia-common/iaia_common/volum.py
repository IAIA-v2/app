"""Volum general d'IAIA: UN sol valor (0-100 %) desat a la Pi i aplicat a TOTES les reproduccions d'IAIA.

Independent del sistema de veu (Piper, Matxa, Moshi...): només decideix el guany de cada tipus de so; qui reprodueix
(pw-play) l'aplica al seu propi flux. L'altaveu del sistema (PipeWire) i el micròfon NO es toquen mai.

Escala: 50 % = el nivell «normal» d'abans (veu 0,50, àudio de família 0,30, so d'avís 0,22). Lineal respecte al 50 %.
Seguretat: cada classe té un sostre (mai més fort que això) i un terra (el 0 % no deixa IAIA muda: així sempre es pot recuperar
per veu o des de l'app; els avisos mai queden silenciats).
Reversió: esborrar ~/.local/share/iaia-volum/ torna als valors fixos d'abans (50 %).
"""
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

# classe: (guany al 50 %, sostre, terra)
CLASSES = {
    "veu": (0.50, 0.90, 0.05),     # veu de la Iaia, respostes, missatges de text, trucades, temporitzadors i senyals d'OVOS
    "audio": (0.30, 0.55, 0.04),   # àudio original d'un familiar (més baix que la veu de la Iaia perquè no sigui exagerat)
    "avis": (0.22, 0.45, 0.12),    # so dels recordatoris: terra alt, no es pot silenciar per accident
    "senyal": (0.50, 0.75, 0.10),  # pitjada de gravació i altres senyals curts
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
    """Valor real vigent (si el fitxer no existeix o és il·legible: 50 %, el normal)."""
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


def set_pct(new, by=""):
    """Desa de forma atòmica i persistent. Torna l'estat resultant (només és «aplicat» quan això torna)."""
    with _lock():
        cur = _read()
        st = {"pct": clamp(new), "rev": cur["rev"] + 1, "t": int(time.time()), "by": str(by)[:30]}
        tmp = PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, PATH)
        return st


def change(delta=STEP, by=""):
    """Relatiu al valor que té la Pi ara mateix (no al que veu cada app): evita conflictes entre familiars."""
    with _lock():
        cur = _read()
    return set_pct(cur["pct"] + int(delta), by)


def reset(by=""):
    return set_pct(DEFAULT, by)


def gain(cls="veu", percent=None):
    """Guany lineal (el que s'ha de passar a pw-play --volume) per a una classe de so."""
    base, cap, floor = CLASSES.get(cls, CLASSES["veu"])
    p = pct() if percent is None else clamp(percent)
    return round(max(floor, min(cap, base * p / 50.0)), 3)


WORDS = {0: "zero", 10: "deu", 20: "vint", 30: "trenta", 40: "quaranta", 50: "cinquanta", 60: "seixanta", 70: "setanta",
         80: "vuitanta", 90: "noranta", 100: "cent"}
UNITS = ["", "un", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou"]


def words(p):
    """Percentatge en lletres (per dir-lo bé en veu alta: «setanta», «vint-i-cinc»)."""
    p = clamp(p)
    if p in WORDS:
        return WORDS[p]
    d, u = (p // 10) * 10, p % 10
    if p < 10:
        return UNITS[p]
    if p < 20:
        return ["onze", "dotze", "tretze", "catorze", "quinze", "setze", "disset", "divuit", "dinou"][p - 11]
    return WORDS[d] + ("-i-" if d == 20 else "-") + UNITS[u]
