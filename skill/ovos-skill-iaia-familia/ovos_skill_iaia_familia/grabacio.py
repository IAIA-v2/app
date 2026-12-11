"""Recording of the elderly person's voice with the IAIA microphone (voice messages, issue #15).

No OVOS dependencies: it can be tested off the Pi. Three pieces:
  * analitza(frames, ...)  -> decides when the voice starts and ends (energy + adaptive background noise).
  * captura(...)           -> generates PCM frames reading from the microphone (pw-record); always kills the process at the end.
  * decideix(text)         -> interprets the confirmation answer (send / repeat / listen / cancel).
Guarantees: never records more than MAX_S seconds, and if nobody speaks within ESPERA_S seconds it ends by itself."""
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
MAX_S = 60.0              # message limit
ESPERA_S = 8.0            # if nobody starts speaking within this time, give up
SILENCI_S = 1.8           # silence after speaking that ends the recording
MIN_VEU_S = 0.5           # less voice than this is not a message
PREROLL_S = 0.3
MIN_LLINDAR = 450.0       # minimum RMS to count as "voice" (the room background noise is ~300)


def _rms(frame):
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float64)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


def analitza(frames, max_s=MAX_S, espera_s=ESPERA_S, silenci_s=SILENCI_S, min_veu_s=MIN_VEU_S, now=time.monotonic):
    """frames: iterable of PCM s16 mono 16 kHz frames of FRAME_BYTES. Returns (pcm, reason, seconds_of_voice).
        reason: 'silenci' (natural end) | 'max' (60 s) | 'sense_veu' | 'curt' | 'cancel' | 'fi' (frames ran out)."""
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
            if len(soroll) < 15:                    # first 0.45 s: background noise
                soroll.append(r)
                llindar = max(MIN_LLINDAR, 3.0 * float(np.median(soroll)))
            pre.append(fr)
            pre = pre[-int(PREROLL_S / FRAME_S):]
            seguit = seguit + 1 if r > llindar else 0
            if seguit >= 5:                          # ~150 ms of continuous voice: it has started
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
        if now() - t0 > max_s + espera_s + 10:       # wall-clock safety cut-off, no matter what
            break
    if not comencat:
        return b"", "sense_veu", 0.0
    veu = n_veu * FRAME_S
    pcm = b"".join(out)
    if veu < min_veu_s:
        return b"", "curt", veu
    return pcm, "silenci", veu


def captura(cancel=None, source=None):
    """Microphone frame generator. Can be stopped with cancel (Event) or by closing the generator."""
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
    """Records and stores a wav. Returns (ok, reason, seconds). Never leaves the microphone open on exit."""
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


# ---------- Confirmation ----------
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
MAX_PARAULES_ENVIA = 4         # a confirmation is short; a long phrase (another command, noise) sends nothing


def decideix(text):
    """Returns 'escolta' | 'repeteix' | 'cancela' | 'envia' | None (not understood). Only 'envia' sends anything."""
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
    """The STT tends to distort "envia" (En via, Anbia, En biol, Un dia...): with a VERY short answer that resembles it, it is sent.
        Never with phrases that look like another command (vull, missatge, hora...)."""
    ws = t.split()
    if not ws or len(ws) > 3 or any(w in _NO_CONFIRMA for w in ws):
        return None
    j = "".join(ws)
    if any(difflib.SequenceMatcher(None, j, r).ratio() >= 0.58 for r in _ARRELS):
        return "envia"
    return None
