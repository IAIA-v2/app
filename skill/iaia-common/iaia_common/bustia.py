"""REAL data of the IAIA mailbox (voice messages and reminders) and the sentences built from it. No voice engine or bus.

Everything comes from local records (bridge history and reminders store); nothing is invented or generated with an LLM. It only
READS: consulting the mailbox never marks a reminder as done nor a message as confirmed (only the confirmation does that).
Reusable as is if the voice engine ever changes (Moshi...)."""
import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HIST = os.path.expanduser("~/.local/state/iaia-bridge/history.json")
REM = os.path.expanduser("~/.local/share/iaia-recordatoris/recordatoris.json")
AUDIO_FILES = os.path.expanduser("~/.local/share/iaia-audio/files")
TZ = ZoneInfo("Europe/Madrid")
PAGINA = 3                       # items per batch: short answers, continues on request

DIES = ["dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"]
MESOS = ["", "gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre", "novembre", "desembre"]
_NUM = ["zero", "un", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou", "deu", "onze", "dotze", "tretze", "catorze",
        "quinze", "setze", "disset", "divuit", "dinou", "vint"]
PRIO = {"normal": "normal", "important": "important", "molt": "molt important"}
REP = {"daily": "cada dia", "weekly": "cada setmana", "monthly": "cada mes", "yearly": "cada any"}


def num(n):
    return _NUM[n] if 0 <= n < len(_NUM) else str(n)


def _json(path):
    for k in range(3):                      # the bridge writes this file: if read mid-change, retry
        try:
            with open(path) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}
        except Exception:
            time.sleep(0.15)
    return {}


def now_local():
    return datetime.now(TZ)


# ---------- Voice messages ----------
def _audio_ok(it):
    p = os.path.join(AUDIO_FILES, str(it.get("id", "")) + ".m4a")
    return os.path.isfile(p) and os.path.getsize(p) > 0


def missatges(hist=None, check_file=True):
    """Playable audios from the family (with a file). Returns (pending, old):
        pending = awaiting confirmation, oldest to newest (arrival order);
        old = the rest (confirmed or from before this feature, no evidence of confirmation), newest to oldest."""
    h = hist if hist is not None else _json(HIST)
    its = [i for i in h.get("items", []) if i.get("kind") == "audio" and i.get("dir") != "out"
           and not str(i.get("id", "")).startswith("e2e-") and (not check_file or _audio_ok(i))]
    pend = sorted([i for i in its if i.get("conf") == "pending"], key=lambda i: i.get("t", 0))
    antics = sorted([i for i in its if i.get("conf") != "pending"], key=lambda i: i.get("t", 0), reverse=True)
    return pend, antics


def path_of(it):
    return os.path.join(AUDIO_FILES, str(it["id"]) + ".m4a")


def de_qui(name):
    name = " ".join(str(name or "").split())[:30]
    if not name:
        return "d'un familiar"
    return ("d'" + name) if name[:1].lower() in "aeiouàèéíòóú" else "de " + name


def quan(dt, now=None, prefix=""):
    """"today at 11:07", "yesterday at ...", "Tuesday 8 December at ...". prefix: "d'" for "d'avui"."""
    now = now or now_local()
    dt = dt.astimezone(TZ)
    d = (dt.date() - now.date()).days
    hora = dt.strftime("%H:%M")
    if d == 0:
        dia = "avui"
    elif d == 1:
        dia = "demà"
    elif d == -1:
        dia = "ahir"
    else:
        dia = f"{DIES[dt.weekday()]} {dt.day} de {MESOS[dt.month]}"
    if prefix:
        dia = ("d'" + dia) if dia[:1] in "aeiou" else ("del " + dia if dia[:1] != "d" or dia.startswith("di") else "de " + dia)
        if dia.startswith("del demà"):
            dia = "de demà"
    return f"{dia} a les {hora}"


def frase_missatge(it, now=None):
    t = datetime.fromtimestamp(it.get("t", 0), TZ)
    return f"Missatge {de_qui(it.get('from'))}, {quan(t, now, prefix='d')}."


# ---------- Reminders ----------
def _dt(s):
    try:
        return datetime.fromisoformat(s).astimezone(TZ)
    except Exception:
        return None


def recordatoris(store=None, now=None):
    """Returns (scheduled, pending_confirmation), each a list of dicts {id, when(dt), reason, prio, rep}.
        scheduled: future and active (a recurring one appears once, with its next occurrence), in chronological order.
        pending_confirmation: already rang and the person has not confirmed yet (awaiting answer or unconfirmed)."""
    st = store if store is not None else _json(REM)
    now = now or now_local()
    prog, pend = [], []
    for i in st.get("items", []):
        w = _dt(i.get("when") or "")
        if w is None:
            continue
        e = {"id": i.get("id"), "when": w, "reason": " ".join(str(i.get("reason", "")).split())[:200],
             "prio": i.get("prio") or "normal", "rep": (i.get("rep") or {}).get("freq", "once")}
        s = i.get("state")
        if s in ("awaiting", "unconfirmed"):
            pend.append(e)
        elif s == "pending" and i.get("enabled", True) and w >= now - timedelta(seconds=60):
            prog.append(e)
    prog.sort(key=lambda e: e["when"])
    pend.sort(key=lambda e: e["when"])
    return prog, pend


def frase_recordatori(e, now=None):
    t = f"{quan(e['when'], now)}: {e['reason']}" if e["reason"] else f"{quan(e['when'], now)}"
    t = t.rstrip(".!?") + "."
    extra = []
    if e["prio"] in ("important", "molt"):
        extra.append(PRIO[e["prio"]])
    if e["rep"] in REP:
        extra.append(REP[e["rep"]])
    return t + (" " + ", ".join(extra).capitalize() + "." if extra else "")


def d_avui(llista, now=None):
    now = now or now_local()
    return [e for e in llista if e["when"].date() == now.date()]


# ---------- Opening summary ----------
def _plural(n, un, molts):
    return f"{num(n)} {un if n == 1 else molts}"


def resum(pend_veu, antics, prog, pend_rec):
    """Opening sentence with the real figures and the next question. Returns (text, options) with options ⊂ {'msgs','antics','rec'}."""
    parts, opcions = [], []
    if pend_veu:
        parts.append(_plural(len(pend_veu), "missatge de veu pendent", "missatges de veu pendents"))
        opcions.append("msgs")
    if pend_rec:
        parts.append(_plural(len(pend_rec), "recordatori pendent de confirmar", "recordatoris pendents de confirmar"))
    if prog:
        parts.append(_plural(len(prog), "recordatori programat", "recordatoris programats"))
    if pend_rec or prog:
        opcions.append("rec")
    if not parts:
        txt = "Ara mateix no tens cap missatge pendent ni cap recordatori programat."
    else:
        txt = "Tens " + (parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " i " + parts[-1]) + "."
    if antics:
        if not pend_veu:
            opcions.append("antics")
        txt += f" També guardo {_plural(len(antics), 'missatge anterior', 'missatges anteriors')}."
        if "antics" not in opcions:
            opcions.append("antics")
    if "msgs" in opcions and "rec" in opcions:
        txt += " Vols escoltar els missatges o consultar els recordatoris?"
    elif "msgs" in opcions:
        txt += " Vols escoltar els missatges?"
    elif "rec" in opcions:
        txt += " Vols que et digui els recordatoris?"
    elif "antics" in opcions:
        txt += " Vols escoltar-los?"
    return txt, opcions
