"""Gravació de la veu de la persona gran amb el micròfon d'IAIA (missatges de veu, issue #15).

Sense dependències d'OVOS: es pot provar fora de la Pi. Tres peces:
  * analitza(frames, ...)  -> decideix quan comença i quan acaba la veu (energia + soroll de fons adaptatiu).
  * captura(...)           -> genera trames PCM llegint del micròfon (pw-record); sempre mata el procés en acabar.
  * decideix(text)         -> interpreta la resposta de confirmació (envia / repeteix / escolta / cancel·la).
Garanties: mai es grava més de MAX_S segons, i si ningú parla en ESPERA_S segons s'acaba sola.
"""
import difflib
import difflib
import re
import subprocess
import time
import unicodedata
import wave

import numpy as np

RATE = 16000
FRAME_S = 0.03
FRAME_BYTES = int(RATE * FRAME_S) * 2
MAX_S = 60.0              # límit del missatge
ESPERA_S = 8.0            # si ningú comença a parlar en aquest temps, s'abandona
SILENCI_S = 1.8           # silenci després de parlar que tanca la gravació
MIN_VEU_S = 0.5           # menys veu que això no és un missatge
PREROLL_S = 0.3
MIN_LLINDAR = 450.0       # RMS mínim per considerar «veu» (el soroll de fons de la sala és ~300)


def _rms(frame):
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float64)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


def analitza(frames, max_s=MAX_S, espera_s=ESPERA_S, silenci_s=SILENCI_S, min_veu_s=MIN_VEU_S, now=time.monotonic):
    """frames: iterable de trames PCM s16 mono 16 kHz de FRAME_BYTES. Torna (pcm, motiu, segons_de_veu).
    motiu: 'silenci' (final natural) | 'max' (60 s) | 'sense_veu' | 'curt' | 'cancel' | 'fi' (s'acaben les trames)."""
    soroll, llindar = [], MIN_LLINDAR
    pre, out = [], []
    n_veu = 0
    seguit = 0
    comencat = False
    mut = 0.0
    t0 = now()
    n = 0
    for fr in frames:
        if len(fr) < FRAME_BYTES:
            continue
        n += 1
        r = _rms(fr)
        t = n * FRAME_S
        if not comencat:
            if len(soroll) < 15:                    # primers 0,45 s: soroll de fons
                soroll.append(r)
                llindar = max(MIN_LLINDAR, 3.0 * float(np.median(soroll)))
            pre.append(fr)
            pre = pre[-int(PREROLL_S / FRAME_S):]
            seguit = seguit + 1 if r > llindar else 0
            if seguit >= 5:                          # ~150 ms de veu seguida: ha començat
                comencat = True
                out = list(pre)
                n_veu = seguit
                mut = 0.0
            elif t >= espera_s or now() - t0 > espera_s + 5:
                return b"", "sense_veu", 0.0
        else:
            out.append(fr)
            if r > llindar:
                n_veu += 1
                mut = 0.0
            else:
                mut += FRAME_S
            if mut >= silenci_s:
                break
            if len(out) * FRAME_S >= max_s:
                return b"".join(out), "max", n_veu * FRAME_S
        if now() - t0 > max_s + espera_s + 10:       # tall de seguretat per rellotge, passi el que passi
            break
    if not comencat:
        return b"", "sense_veu", 0.0
    veu = n_veu * FRAME_S
    pcm = b"".join(out)
    if veu < min_veu_s:
        return b"", "curt", veu
    return pcm, "silenci", veu


def captura(cancel=None, source=None):
    """Generador de trames del micròfon. Es pot aturar amb cancel (Event) o tancant el generador."""
    cmd = source or ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        buf = b""
        while True:
            if cancel is not None and cancel.is_set():
                return
            chunk = p.stdout.read(FRAME_BYTES - len(buf))
            if not chunk:
                return
            buf += chunk
            if len(buf) >= FRAME_BYTES:
                yield buf[:FRAME_BYTES]
                buf = buf[FRAME_BYTES:]
    finally:
        try:
            p.kill()
        except Exception:
            pass
        try:
            p.wait(timeout=3)
        except Exception:
            pass


def grava(path, cancel=None, source=None, **kw):
    """Grava i desa un wav. Torna (ok, motiu, segons). Mai deixa el micròfon obert en sortir."""
    g = captura(cancel, source)
    try:
        pcm, motiu, veu = analitza(g, **kw)
    finally:
        g.close()
    if cancel is not None and cancel.is_set():
        return False, "cancel", 0.0
    if not pcm:
        return False, motiu, veu
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return True, motiu, len(pcm) / 2 / RATE


# ---------- Confirmació ----------
def _norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower().replace("'", " ").replace("’", " "))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


_ESCOLTA = ("escolta", "escoltar", "sentir", "reprodueix", "reproduir", "vull sentir")
_REPETEIX = ("torna a gravar", "tornar a gravar", "gravar de nou", "gravar un altre", "gravar una altra", "grava de nou",
             "repeteix", "repetir", "un altre cop", "una altra vegada", "altra vegada", "altre cop", "de nou", "torna ho a provar",
             "gravar ho", "gravar lo", "torna a")
_CANCELA = ("cancel", "deixa ho", "deixa ho estar", "descarta", "oblida", "no vull", "no l envi", "no ho envi", "no envi",
            "no el vull", "res", "no cal")
_ENVIA = ("envia", "envia l", "envia ho", "enviar lo", "enviar l", "endavant", "d acord", "dacord", "vale", "val", "ok",
          "esta be", "si", "clar", "perfecte", "si envia l", "si si")
MAX_PARAULES_ENVIA = 4         # una confirmació és curta; una frase llarga (una altra ordre, soroll) no envia res


def decideix(text):
    """Torna 'escolta' | 'repeteix' | 'cancela' | 'envia' | None (no s'ha entès). Només 'envia' envia res."""
    t = _norm(text)
    if not t:
        return None
    pad = " " + t + " "
    def te(llista):
        return any((" " + _norm(x) + " ") in pad or (len(_norm(x)) > 5 and _norm(x) in t) for x in llista)
    if te(_ESCOLTA):
        return "escolta"
    if te(_REPETEIX):
        return "repeteix"
    if te(_CANCELA) or "no" in t.split():
        return "cancela"
    if len(t.split()) <= MAX_PARAULES_ENVIA and any(" " + _norm(x) + " " in pad for x in _ENVIA):
        return "envia"
    return _difusa(t)


_NO_CONFIRMA = ("vull", "missatge", "audio", "hora", "temps", "quin", "quina")
_ARRELS = ("envia", "enviar", "enviael", "enviarlo", "enviaho")


def _difusa(t):
    """El STT sol deformar «envia» (En via, Anbia, En biol, Un dia...): amb una resposta MOLT curta que s'hi assembla, s'envia.
    Mai amb frases que semblin una altra ordre (vull, missatge, hora...)."""
    ws = t.split()
    if not ws or len(ws) > 3 or any(w in _NO_CONFIRMA for w in ws):
        return None
    j = "".join(ws)
    if any(difflib.SequenceMatcher(None, j, r).ratio() >= 0.58 for r in _ARRELS):
        return "envia"
    return None
