"""Skill de Iaia para las «llamadas» de la familia.

El puente (iaia-bridge.py) recibe por MQTT un mensaje de la familia y lo pasa a esta skill.
La skill:
  1. dice el mensaje en voz alta,
  2. se queda escuchando UNA sola respuesta (sin pronunciar «yaya»),
  3. devuelve lo que ha entendido el STT.

Por qué hay una frase «disparadora»
  get_response() solo captura la respuesta si ovos-core considera a la skill «dueña de la conversación»,
  y ovos-core solo marca así a una skill cuando le despacha una INTENCIÓN. Un evento del bus no basta
  (comprobado en los logs de la Pi: la respuesta acababa en el LLM). Por eso el puente, después de
  entregar el texto, envía la frase fija «inicia la trucada de la família» como si fuera una orden de
  voz: ovos-core la despacha a trucada.intent, y ahí dentro get_response() ya funciona.
  La respuesta de la persona no llega al LLM ni a las demás skills.

Mensajes del bus (todos con data {"id": ...}):
  iaia.familia.ask       (puente -> skill)   data: id, text   (se guarda, aún no se dice)
  iaia.familia.accepted  (skill -> puente)   texto recibido
  iaia.familia.cancel    (puente -> skill)   data: id         (olvida el texto pendiente)
  iaia.familia.started   (skill -> puente)   la intención ha llegado y la skill empieza
  iaia.familia.spoken    (skill -> puente)   ha terminado de decir el mensaje
  iaia.familia.listening (skill -> puente)   escuchando la respuesta
  iaia.familia.reply     (skill -> puente)   data: ok, text ("" si no hubo respuesta), error
"""
import collections
import os
import re
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid

from ovos_bus_client.message import Message
from ovos_workshop.decorators import intent_handler
from ovos_workshop.skills import OVOSSkill

from iaia_common import escolta as ESCOLTA
from iaia_common import escoltat as ESC
from iaia_common import esdeveniments as ES
from iaia_common import reproductor as RP
from iaia_common import volum as VOL

from . import grabacio as GR
from . import miclock as ML

PENDING_TTL_S = 60


def _norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()
AUDIO_DIR = os.path.expanduser("~/.local/share/iaia-audio")     # missatges de veu (els gestiona el pont; mode 700)
AUDIO_FILES = os.path.join(AUDIO_DIR, "files")
AUDIO_OFF = os.path.join(AUDIO_DIR, "audio_off")                # interruptor: si existeix, els missatges de veu estan desactivats
CONFIRM_OFF = os.path.join(AUDIO_DIR, "confirm_off")         # interruptor: si existeix, no es pregunta «Has escoltat el missatge?»
AUDIO_MAX_REPLAYS = 2          # «torna'l a posar»: com a màxim dues repeticions per missatge
AUDIO_MAX_PLAY_S = 75          # tall de seguretat de la reproducció (el límit de l'àudio és 60 s)
AUDIO_LOCK_WAIT_S = 150        # espera màxima per al micròfon/altaveu (un recordatori en curs pot trigar ~1 min)
AUDIO_MAX_PENDING = 5
REC_DIR = os.path.join(AUDIO_DIR, "tmp")                         # gravacions locals provisionals (s'esborren sempre en acabar)
SND_ON = os.path.expanduser("~/snd/on-sfx.wav")                  # senyal d'inici de la gravació (el mateix del micròfon)
SND_OFF = os.path.expanduser("~/snd/off-sfx.wav")
REC_MAX_RONDES = 3             # com a màxim 3 gravacions per ordre
REC_MAX_DUBTES = 3             # respostes buides o no enteses abans d'abandonar sense enviar res
REC_SEND_WAIT_S = 30           # espera del pont en desar l'àudio
APP_SENT_WAIT_S = 15      # el puente tarda hasta ~5 s esperando a la app, más la publicación


class IaiaFamiliaSkill(OVOSSkill):
    def initialize(self):
        self._pending = collections.OrderedDict()      # id -> (texto, hora)
        self.add_event("iaia.familia.ask", self.handle_ask)
        self.add_event("iaia.familia.cancel", self.handle_cancel)
        self._sending = threading.Lock()
        self._sent_waiters = {}                         # id del mensaje -> [Event, datos]
        self.add_event("iaia.app.sent", self.handle_app_sent)
        # missatges de veu (app -> Iaia): anunci breu + reproducció de l'àudio original, sense Piper ni transcripció
        self._aud_lock = threading.Lock()
        self._aud_seen = collections.OrderedDict()      # id -> hora: un àudio mai se sent dues vegades
        self._aud_cancel = {}                           # id -> Event
        self._aud_proc = None
        self.add_event("iaia.audio.play", self.handle_audio_play)
        self.add_event("iaia.audio.cancel", self.handle_audio_cancel)
        self.add_event("mycroft.stop", self._on_global_stop)
        # missatges de veu (Iaia -> app): gravació amb el micròfon d'IAIA
        self._rec_cancel = None
        self._out_waiters = {}                          # id -> [Event, dades]
        self.add_event("iaia.audio.out.result", self._on_audio_out_result)

    def _is_stt_hallucination(self, text):
        """Whisper, cuando oye silencio o ruido, «dicta» frases de su initial_prompt (o la pregunta que IAIA acaba de hacer), a veces
        mezcladas. Eso no es lo que ha dicho la persona: se descarta (iaia_common.escoltat.es_allucinacio)."""
        try:
            prompt = (self.config_core.get("stt", {}).get("ovos-stt-plugin-fasterwhisper", {}) or {}).get("initial_prompt", "") or ""
        except Exception:
            prompt = ""
        return ESC.es_allucinacio(text, prompt)

    # ---- Missatges de veu: reproduir el de la família ----
    def _audio_on(self):
        return not os.path.exists(AUDIO_OFF)

    def handle_audio_play(self, message):
        d = message.data
        aid, name = str(d.get("id", "")), " ".join(str(d.get("from", "")).split())[:30]
        real = os.path.realpath(str(d.get("path", "")))
        if not self._audio_on() or not aid or not real.startswith(AUDIO_FILES + os.sep) or not os.path.isfile(real):
            return                                        # sense «accepted»: el pont deixa l'àudio sense reproduir
        with self._aud_lock:
            if aid in self._aud_seen or len(self._aud_cancel) >= AUDIO_MAX_PENDING:
                return
            self._aud_seen[aid] = time.time()
            while len(self._aud_seen) > 100:
                self._aud_seen.popitem(last=False)
            ev = self._aud_cancel[aid] = threading.Event()
        self._emit("iaia.audio.accepted", id=aid)
        threading.Thread(target=self._audio_worker, args=(aid, name, real, ev), name="iaia-audio-play", daemon=True).start()

    def handle_audio_cancel(self, message):
        ev = self._aud_cancel.get(str(message.data.get("id", "")))
        if ev:
            ev.set()
        self._kill_audio()

    def _on_global_stop(self, message):
        if self._rec_cancel is not None:
            self._rec_cancel.set()
        for ev in list(self._aud_cancel.values()):
            ev.set()
        self._kill_audio()

    def _kill_audio(self):
        p = self._aud_proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass

    def _mic_mute(self):
        """Silencia el micròfon mentre sona l'àudio (que no activi «Yaya»). Només si sabem que no ho estava ja."""
        return RP.mic_mute(self.bus)

    def _mic_unmute(self):
        RP.mic_unmute(self.bus)

    def _play_file(self, path, ev):
        """Toca l'àudio original amb el volum general (classe «audio»); es reajusta en viu si el volum canvia. Torna (ok, error)."""
        return RP.play_file(path, ev, cls="audio", max_s=AUDIO_MAX_PLAY_S)

    def _reproduir(self, path, ev):
        """Silencia el micròfon, toca l'àudio i el retorna SEMPRE (finally + temporitzador de seguretat)."""
        muted = self._mic_mute()
        wd = None
        if muted:
            wd = threading.Timer(AUDIO_MAX_PLAY_S + 30, self._mic_unmute)
            wd.daemon = True
            wd.start()
        try:
            return self._play_file(path, ev)
        finally:
            if muted:
                self._mic_unmute()
            if wd:
                wd.cancel()
            time.sleep(0.8)                            # la cua de l'altaveu no ha d'entrar al micròfon

    def _audio_worker(self, aid, name, path, ev):
        ok, err = False, ""
        informat = False
        try:
            with ML.hold(timeout=AUDIO_LOCK_WAIT_S, cancel=ev) as got:
                if not got:
                    err = "ocupat"
                    return
                if ev.is_set() or not self._audio_on():
                    err = "cancel·lat"
                    return
                de = ("d'" + name if name[:1].lower() in "aeiouàèéíòóú" else "de " + name) if name else "d'un familiar"
                self.speak(f"Tens un missatge de veu {de}.", wait=True)
                if ev.is_set():
                    err = "cancel·lat"
                    return
                time.sleep(0.3)
                ok, err = self._reproduir(path, ev)
                self._emit("iaia.audio.played", id=aid, ok=ok, error=err)      # estat tècnic: reproduït (NO és «confirmat»)
                informat = True
                if ok and not ev.is_set() and self._audio_on() and not os.path.exists(CONFIRM_OFF):
                    self._confirmar_escoltat(aid, path, ev)
        except Exception as e:
            self.log.exception("Error reproduint el missatge de veu")
            ok, err = False, str(e)[:100]
        finally:
            self._aud_cancel.pop(aid, None)
            if not informat:
                self._emit("iaia.audio.played", id=aid, ok=ok, error=err)
            self.log.info("Missatge de veu %s: %s", aid, "reproduït" if ok else "no reproduït (" + err + ")")

    def _confirmar_escoltat(self, aid, path, ev):
        """«Has escoltat el missatge?» Només una resposta explícita («sí», «vale», «l'he escoltat»...) el confirma; amb silenci,
        negació o resposta ambigua queda pendent a la bústia. Màxim AUDIO_MAX_REPLAYS repeticions. Dins del candado del micròfon."""
        for ronda in range(1 + AUDIO_MAX_REPLAYS):
            if ev.is_set():
                return
            try:
                r = ESCOLTA.pregunta(self, "Has escoltat el missatge?")
            except Exception:
                self.log.exception("Error d'escolta en la confirmació de l'àudio %s", aid)
                return
            if r and self._is_stt_hallucination(r):
                r = ""
            dec = ESC.decideix(r)
            self.log.info("Missatge de veu %s: «%s» -> %s", aid, r[:60], dec or "sense resposta clara")
            if dec == "si":
                ES.push("confirm", aid)
                self._emit("iaia.audio.spool")
                self.speak("Entesos, ho he apuntat.", wait=True)
                return
            if dec == "repeteix" and ronda < AUDIO_MAX_REPLAYS:
                ok, err = self._reproduir(path, ev)
                if ok:
                    ES.push("played", aid)
                    self._emit("iaia.audio.spool")
                continue
            if dec == "no":
                self.speak("Cap problema, el deixo a la bústia perquè l'escoltis quan vulguis.", wait=True)
            return                                      # silenci o resposta ambigua: queda pendent, sense insistir

    def _emit(self, name, **data):
        self.bus.emit(Message(name, data))

    def _expire(self):
        limit = time.time() - PENDING_TTL_S
        for k in [k for k, (_, t) in self._pending.items() if t < limit]:
            self._pending.pop(k, None)

    def handle_ask(self, message):
        mid = message.data.get("id", "")
        text = str(message.data.get("text", "")).strip()
        if not text:
            return self._emit("iaia.familia.reply", id=mid, ok=False, error="Mensaje vacío")
        self._expire()
        self._pending[mid] = (text, time.time())
        self._emit("iaia.familia.accepted", id=mid)

    def handle_cancel(self, message):
        self._pending.pop(message.data.get("id", ""), None)

    @intent_handler("trucada.intent")
    def handle_trucada(self, message):
        self._expire()
        if not self._pending:
            return                       # alguien dijo la frase sin que haya una llamada pendiente: no hacer nada
        mid, (text, _) = self._pending.popitem(last=False)
        self._emit("iaia.familia.started", id=mid)
        lk = ML.hold(timeout=AUDIO_LOCK_WAIT_S)       # micròfon/altaveu: no es barreja amb un missatge de veu ni un recordatori
        lk.__enter__()
        try:
            self.speak(text, wait=True)
            self._emit("iaia.familia.spoken", id=mid)
            self._emit("iaia.familia.listening", id=mid)
            # Diálogo vacío = solo abre el micrófono. num_retries=0: un único intento, sin reinsistir.
            reply = self.get_response(num_retries=0, message=message)
            reply = (reply or "").strip()
            if reply and self._is_stt_hallucination(reply):
                self.log.info("Resposta descartada: coincideix amb el initial_prompt del STT (al·lucinació): %s", reply[:60])
                reply = ""
            self.log.info("Respuesta a la familia %s: %s", mid, reply[:80] if reply else "(ninguna)")
            self._emit("iaia.familia.reply", id=mid, ok=True, text=reply)
        except Exception as e:
            self.log.exception("Error en la llamada de la familia")
            self._emit("iaia.familia.reply", id=mid, ok=False, error=str(e))
        finally:
            lk.__exit__(None, None, None)

    # ---- Mensajes voluntarios de la persona mayor hacia la app (issue #7) ----
    def handle_app_sent(self, message):
        w = self._sent_waiters.get(message.data.get("id", ""))
        if w:
            w[1] = dict(message.data)
            w[0].set()

    @intent_handler("missatge.intent")
    def handle_missatge(self, message):
        if not self._sending.acquire(blocking=False):   # ya hay un envío en curso: no duplicar
            return
        lk = ML.hold(timeout=AUDIO_LOCK_WAIT_S)
        lk.__enter__()
        try:
            self.speak("Quin missatge vols enviar?", wait=True)
            # Diálogo vacío = solo abre el micro; num_retries=0: un único intento, sin exigir «yaya».
            text = (self.get_response(num_retries=0, message=message) or "").strip()
            if text and self._is_stt_hallucination(text):
                self.log.info("Missatge voluntari: descartat, coincideix amb el initial_prompt del STT (al·lucinació): %s", text[:60])
                text = ""
            if not text or not any(ch.isalnum() for ch in text):
                self.log.info("Missatge voluntari: no s'ha detectat veu, no s'envia res")
                self.speak("No he sentit cap missatge, així que no he enviat res.", wait=True)
                return
            mid = "v" + uuid.uuid4().hex[:10]
            w = [threading.Event(), {}]
            self._sent_waiters[mid] = w
            self.bus.emit(Message("iaia.app.send", {"id": mid, "text": text, "source": "iaia_voluntary"}))
            got = w[0].wait(APP_SENT_WAIT_S)
            res = w[1] if got else {}
            self.log.info("Missatge voluntari %s: %s", mid, res.get("stage", "sense resposta del pont"))
            if res.get("ok") and res.get("stage") == "delivered":
                self.speak("Missatge enviat.", wait=True)
            elif res.get("ok"):
                # Publicado en el broker, pero la app aún no ha confirmado la recepción.
                self.speak("He enviat el missatge, però encara no tinc confirmació que l'hagin rebut.", wait=True)
            elif res.get("error") == "duplicat":
                self.speak("Aquest missatge ja l'he enviat fa un moment.", wait=True)
            else:
                self.speak("No he pogut enviar el missatge.", wait=True)
        except Exception:
            self.log.exception("Error enviant el missatge voluntari")
            try:
                self.speak("No he pogut enviar el missatge.", wait=True)
            except Exception:
                pass
        finally:
            self._sent_waiters.pop(mid if "mid" in locals() else "", None)
            lk.__exit__(None, None, None)
            self._sending.release()

    # ---- Missatges de veu: gravar la veu real de la persona gran i enviar-la a la app (issue #15) ----
    def _on_audio_out_result(self, message):
        w = self._out_waiters.get(str(message.data.get("id", "")))
        if w:
            w[1] = dict(message.data)
            w[0].set()

    def _beep(self, path):
        try:
            subprocess.run(["pw-play", "--volume", str(VOL.gain("senyal")), path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        except Exception:
            pass

    def _gravar(self, ev):
        """Una gravació amb el micròfon d'IAIA. El micròfon d'OVOS s'silencia només mentre dura i es retorna SEMPRE
        (finally + temporitzador de seguretat). Torna (ok, motiu, segons, ruta)."""
        os.makedirs(REC_DIR, mode=0o700, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="iaia-rec-", dir=REC_DIR)
        os.close(fd)
        muted = self._mic_mute()
        wd = None
        if muted:
            wd = threading.Timer(GR.MAX_S + GR.ESPERA_S + 40, self._mic_unmute)
            wd.daemon = True
            wd.start()
        try:
            ok, motiu, dur = GR.grava(path, cancel=ev)
        except Exception as e:
            self.log.exception("Error gravant el missatge de veu")
            ok, motiu, dur = False, "error", 0.0
        finally:
            if muted:
                self._mic_unmute()
            if wd:
                wd.cancel()
        return ok, motiu, dur, path

    def _confirmar_veu(self, message, primera):
        """Pregunta i escolta UNA resposta. Torna 'envia' | 'repeteix' | 'escolta' | 'cancela' | None."""
        self.speak("Vols que l'enviï? També pots dir: escolta'l, torna a gravar o cancel·la." if primera
                   else "Digues: envia, escolta, torna a gravar o cancel·la.", wait=True)
        r = (self.get_response(num_retries=0, message=message) or "").strip()
        if r and self._is_stt_hallucination(r):
            r = ""
        self.log.info("Missatge de veu: resposta de confirmació «%s»", r[:60])
        return GR.decideix(r)

    @intent_handler("missatge_veu.intent")
    def handle_missatge_veu(self, message):
        if not self._audio_on():
            self.speak("Els missatges de veu estan desactivats.", wait=True)
            return
        if not self._sending.acquire(blocking=False):   # ja hi ha un enviament en curs
            return
        ev = self._rec_cancel = threading.Event()
        fitxers = []
        try:
            with ML.hold(timeout=AUDIO_LOCK_WAIT_S, cancel=ev) as got:
                if not got:
                    self.log.warning("Missatge de veu: micròfon ocupat, s'abandona")
                    return
                self._flux_missatge_veu(message, ev, fitxers)
        except Exception:
            self.log.exception("Error en el missatge de veu")
            try:
                self.speak("No he pogut enviar el missatge de veu.", wait=True)
            except Exception:
                pass
        finally:
            self._rec_cancel = None
            for f in fitxers:
                try:
                    os.remove(f)
                except OSError:
                    pass
            self._sending.release()

    def _flux_missatge_veu(self, message, ev, fitxers):
        dubtes = 0
        for ronda in range(REC_MAX_RONDES):
            self.speak("Digues el teu missatge després del senyal. Quan acabis, queda't en silenci." if ronda == 0
                       else "Torna a dir-lo després del senyal.", wait=True)
            if ev.is_set():
                return
            time.sleep(0.2)
            self._beep(SND_ON)
            time.sleep(0.25)                           # que el senyal no entri a la gravació
            ok, motiu, dur, wav = self._gravar(ev)
            fitxers.append(wav)
            self._beep(SND_OFF)
            if ev.is_set():
                self.log.info("Missatge de veu: cancel·lat durant la gravació")
                return
            if not ok:
                self.log.info("Missatge de veu: sense gravació útil (%s)", motiu)
                self.speak("El missatge ha quedat massa curt, així que no he enviat res." if motiu == "curt"
                           else "No he sentit cap missatge, així que no he enviat res.", wait=True)
                return
            self.log.info("Missatge de veu gravat: %.1f s (%s)", dur, motiu)
            while True:
                if ev.is_set():
                    return
                dec = self._confirmar_veu(message, primera=(dubtes == 0))
                if dec is None:
                    dubtes += 1
                    if dubtes >= REC_MAX_DUBTES:
                        self.speak("No he rebut cap resposta clara, així que no he enviat res.", wait=True)
                        return
                    continue
                if dec == "escolta":
                    muted = self._mic_mute()
                    try:
                        self._play_file(wav, ev)
                    finally:
                        if muted:
                            self._mic_unmute()
                    time.sleep(0.5)
                    continue
                break
            if dec == "cancela":
                self.speak("Entesos, no he enviat res.", wait=True)
                return
            if dec == "repeteix":
                continue
            return self._enviar_veu(wav)                # només aquí (resposta «envia») s'envia res
        self.speak("Ho hem provat massa vegades. No he enviat res.", wait=True)

    def _enviar_veu(self, wav):
        aid = "iaia-" + uuid.uuid4().hex[:12]
        w = [threading.Event(), {}]
        self._out_waiters[aid] = w
        try:
            self.bus.emit(Message("iaia.audio.out", {"id": aid, "path": wav}))
            got = w[0].wait(REC_SEND_WAIT_S)
            res = w[1] if got else {}
        finally:
            self._out_waiters.pop(aid, None)
        self.log.info("Missatge de veu %s: %s", aid, "enviat" if res.get("ok") else "error " + str(res.get("error", "sense resposta del pont")))
        self.speak("Missatge de veu enviat." if res.get("ok") else "No he pogut enviar el missatge de veu.", wait=True)
