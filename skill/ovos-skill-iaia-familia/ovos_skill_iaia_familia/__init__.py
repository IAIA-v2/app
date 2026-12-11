"""IAIA skill for the family "calls".

The bridge (iaia-bridge.py) receives a family message over MQTT and passes it to this skill.
The skill:
  1. says the message aloud,
  2. keeps listening for ONE single answer (without saying "yaya"),
  3. returns what the STT understood.

Why there is a "trigger" phrase
  get_response() only captures the answer if ovos-core considers the skill the "owner of the conversation",
  and ovos-core only marks a skill that way when it dispatches an INTENT to it. A bus event is not enough
  (checked in the Pi logs: the answer ended up in the LLM). So the bridge, after
  delivering the text, sends the fixed phrase "inicia la trucada de la família" as if it were a voice
  command: ovos-core dispatches it to trucada.intent, and inside it get_response() works.
  The person's answer does not reach the LLM nor the other skills.

Bus messages (all with data {"id": ...}):
  iaia.familia.ask       (bridge -> skill)   data: id, text   (stored, not said yet)
  iaia.familia.accepted  (skill -> bridge)   text received
  iaia.familia.cancel    (bridge -> skill)   data: id         (forget the pending text)
  iaia.familia.started   (skill -> bridge)   the intent arrived and the skill starts
  iaia.familia.spoken    (skill -> bridge)   finished saying the message
  iaia.familia.listening (skill -> bridge)   listening for the answer
  iaia.familia.reply     (skill -> bridge)   data: ok, text ("" if no answer), error"""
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
AUDIO_DIR = os.path.expanduser("~/.local/share/iaia-audio")     # voice messages (handled by the bridge; mode 700)
AUDIO_FILES = os.path.join(AUDIO_DIR, "files")
AUDIO_OFF = os.path.join(AUDIO_DIR, "audio_off")                # switch: if it exists, voice messages are disabled
CONFIRM_OFF = os.path.join(AUDIO_DIR, "confirm_off")         # switch: if it exists, "Did you listen to the message?" is not asked
AUDIO_MAX_REPLAYS = 2          # "put it back on": at most two repetitions per message
AUDIO_MAX_PLAY_S = 75          # playback safety cut-off (the audio limit is 60 s)
AUDIO_LOCK_WAIT_S = 150        # maximum wait for the microphone/speaker (a reminder in progress may take ~1 min)
AUDIO_MAX_PENDING = 5
REC_DIR = os.path.join(AUDIO_DIR, "tmp")                         # provisional local recordings (always deleted at the end)
SND_ON = os.path.expanduser("~/snd/on-sfx.wav")                  # recording start signal (the same as the microphone's)
SND_OFF = os.path.expanduser("~/snd/off-sfx.wav")
REC_MAX_RONDES = 3             # at most 3 recordings per command
REC_MAX_DUBTES = 3             # empty or not understood answers before giving up without sending anything
REC_SEND_WAIT_S = 30           # bridge wait while storing the audio
APP_SENT_WAIT_S = 15      # the bridge takes up to ~5 s waiting for the app, plus the publication


class IaiaFamiliaSkill(OVOSSkill):
    def initialize(self):
        self._pending = collections.OrderedDict()      # id -> (text, time)
        self.add_event("iaia.familia.ask", self.handle_ask)
        self.add_event("iaia.familia.cancel", self.handle_cancel)
        self._sending = threading.Lock()
        self._sent_waiters = {}                         # message id -> [Event, data]
        self.add_event("iaia.app.sent", self.handle_app_sent)
        # voice messages (app -> IAIA): short announcement + playback of the original audio, without Piper or transcription
        self._aud_lock = threading.Lock()
        self._aud_seen = collections.OrderedDict()      # id -> time: an audio is never heard twice
        self._aud_cancel = {}                           # id -> Event
        self._aud_proc = None
        self.add_event("iaia.audio.play", self.handle_audio_play)
        self.add_event("iaia.audio.cancel", self.handle_audio_cancel)
        self.add_event("mycroft.stop", self._on_global_stop)
        # voice messages (IAIA -> app): recording with the IAIA microphone
        self._rec_cancel = None
        self._out_waiters = {}                          # id -> [Event, data]
        self.add_event("iaia.audio.out.result", self._on_audio_out_result)

    def _is_stt_hallucination(self, text):
        """Whisper, when it hears silence or noise, "dictates" phrases from its initial_prompt (or the question IAIA just asked), sometimes
                mixed. That is not what the person said: it is discarded (iaia_common.escoltat.es_allucinacio)."""
        try:
            prompt = (self.config_core.get("stt", {}).get("ovos-stt-plugin-fasterwhisper", {}) or {}).get("initial_prompt", "") or ""
        except Exception:
            prompt = ""
        return ESC.es_allucinacio(text, prompt)

    # ---- Voice messages: play the family's one ----
    def _audio_on(self):
        return not os.path.exists(AUDIO_OFF)

    def handle_audio_play(self, message):
        d = message.data
        aid, name = str(d.get("id", "")), " ".join(str(d.get("from", "")).split())[:30]
        real = os.path.realpath(str(d.get("path", "")))
        if not self._audio_on() or not aid or not real.startswith(AUDIO_FILES + os.sep) or not os.path.isfile(real):
            return                                        # without "accepted": the bridge leaves the audio unplayed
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
        """Mutes the microphone while the audio plays (so it does not trigger "Yaya"). Only if we know it was not already muted."""
        return RP.mic_mute(self.bus)

    def _mic_unmute(self):
        RP.mic_unmute(self.bus)

    def _play_file(self, path, ev):
        """Plays the original audio at the general volume ("audio" class); readjusted live if the volume changes. Returns (ok, error)."""
        return RP.play_file(path, ev, cls="audio", max_s=AUDIO_MAX_PLAY_S)

    def _reproduir(self, path, ev):
        """Mutes the microphone, plays the audio and ALWAYS gives it back (finally + safety timer)."""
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
            time.sleep(0.8)                            # the speaker queue must not enter the microphone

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
                self._emit("iaia.audio.played", id=aid, ok=ok, error=err)      # technical state: played (NOT "confirmed")
                informat = True
                if ok and not ev.is_set() and self._audio_on() and not os.path.exists(CONFIRM_OFF):
                    self._confirmar_escoltat(aid, path, ev)
        except Exception as e:
            self.log.exception("Error playing the voice message")
            ok, err = False, str(e)[:100]
        finally:
            self._aud_cancel.pop(aid, None)
            if not informat:
                self._emit("iaia.audio.played", id=aid, ok=ok, error=err)
            self.log.info("Voice message %s: %s", aid, "reproduït" if ok else "no reproduït (" + err + ")")

    def _confirmar_escoltat(self, aid, path, ev):
        """"Did you listen to the message?" Only an explicit answer ("sí", "vale", "l'he escoltat"...) confirms it; with silence,
                negation or an ambiguous answer it stays pending in the mailbox. At most AUDIO_MAX_REPLAYS repetitions. Inside the microphone lock."""
        for ronda in range(1 + AUDIO_MAX_REPLAYS):
            if ev.is_set():
                return
            try:
                r = ESCOLTA.pregunta(self, "Has escoltat el missatge?")
            except Exception:
                self.log.exception("Listening error in the confirmation of audio %s", aid)
                return
            if r and self._is_stt_hallucination(r):
                r = ""
            dec = ESC.decideix(r)
            self.log.info("Voice message %s: '%s' -> %s", aid, r[:60], dec or "sense resposta clara")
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
            return                                      # silence or ambiguous answer: stays pending, without insisting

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
            return                       # someone said the phrase without a pending call: do nothing
        mid, (text, _) = self._pending.popitem(last=False)
        self._emit("iaia.familia.started", id=mid)
        lk = ML.hold(timeout=AUDIO_LOCK_WAIT_S)       # microphone/speaker: not mixed with a voice message or a reminder
        lk.__enter__()
        try:
            self.speak(text, wait=True)
            self._emit("iaia.familia.spoken", id=mid)
            self._emit("iaia.familia.listening", id=mid)
            # Empty dialog = only opens the microphone. num_retries=0: a single attempt, no insisting.
            reply = self.get_response(num_retries=0, message=message)
            reply = (reply or "").strip()
            if reply and self._is_stt_hallucination(reply):
                self.log.info("Answer discarded: matches the STT initial_prompt (hallucination): %s", reply[:60])
                reply = ""
            self.log.info("Answer to the family %s: %s", mid, reply[:80] if reply else "(ninguna)")
            self._emit("iaia.familia.reply", id=mid, ok=True, text=reply)
        except Exception as e:
            self.log.exception("Error in the family call")
            self._emit("iaia.familia.reply", id=mid, ok=False, error=str(e))
        finally:
            lk.__exit__(None, None, None)

    # ---- Voluntary messages from the elderly person to the app (issue #7) ----
    def handle_app_sent(self, message):
        w = self._sent_waiters.get(message.data.get("id", ""))
        if w:
            w[1] = dict(message.data)
            w[0].set()

    @intent_handler("missatge.intent")
    def handle_missatge(self, message):
        if not self._sending.acquire(blocking=False):   # a send is already in progress: do not duplicate
            return
        lk = ML.hold(timeout=AUDIO_LOCK_WAIT_S)
        lk.__enter__()
        try:
            self.speak("Quin missatge vols enviar?", wait=True)
            # Empty dialog = only opens the mic; num_retries=0: a single attempt, without requiring "yaya".
            text = (self.get_response(num_retries=0, message=message) or "").strip()
            if text and self._is_stt_hallucination(text):
                self.log.info("Voluntary message: discarded, matches the STT initial_prompt (hallucination): %s", text[:60])
                text = ""
            if not text or not any(ch.isalnum() for ch in text):
                self.log.info("Voluntary message: no voice detected, nothing is sent")
                self.speak("No he sentit cap missatge, així que no he enviat res.", wait=True)
                return
            mid = "v" + uuid.uuid4().hex[:10]
            w = [threading.Event(), {}]
            self._sent_waiters[mid] = w
            self.bus.emit(Message("iaia.app.send", {"id": mid, "text": text, "source": "iaia_voluntary"}))
            got = w[0].wait(APP_SENT_WAIT_S)
            res = w[1] if got else {}
            self.log.info("Voluntary message %s: %s", mid, res.get("stage", "sense resposta del pont"))
            if res.get("ok") and res.get("stage") == "delivered":
                self.speak("Missatge enviat.", wait=True)
            elif res.get("ok"):
                # Published on the broker, but the app has not yet confirmed receipt.
                self.speak("He enviat el missatge, però encara no tinc confirmació que l'hagin rebut.", wait=True)
            elif res.get("error") == "duplicat":
                self.speak("Aquest missatge ja l'he enviat fa un moment.", wait=True)
            else:
                self.speak("No he pogut enviar el missatge.", wait=True)
        except Exception:
            self.log.exception("Error sending the voluntary message")
            try:
                self.speak("No he pogut enviar el missatge.", wait=True)
            except Exception:
                pass
        finally:
            self._sent_waiters.pop(mid if "mid" in locals() else "", None)
            lk.__exit__(None, None, None)
            self._sending.release()

    # ---- Voice messages: record the elderly person's real voice and send it to the app (issue #15) ----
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
        """One recording with the IAIA microphone. The OVOS microphone is muted only while it lasts and ALWAYS given back
                (finally + safety timer). Returns (ok, reason, seconds, path)."""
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
            self.log.exception("Error recording the voice message")
            ok, motiu, dur = False, "error", 0.0
        finally:
            if muted:
                self._mic_unmute()
            if wd:
                wd.cancel()
        return ok, motiu, dur, path

    def _confirmar_veu(self, message, primera):
        """Asks and listens for ONE answer. Returns 'envia' | 'repeteix' | 'escolta' | 'cancela' | None."""
        self.speak("Vols que l'enviï? També pots dir: escolta'l, torna a gravar o cancel·la." if primera
                   else "Digues: envia, escolta, torna a gravar o cancel·la.", wait=True)
        r = (self.get_response(num_retries=0, message=message) or "").strip()
        if r and self._is_stt_hallucination(r):
            r = ""
        self.log.info("Voice message: confirmation answer '%s'", r[:60])
        return GR.decideix(r)

    @intent_handler("missatge_veu.intent")
    def handle_missatge_veu(self, message):
        if not self._audio_on():
            self.speak("Els missatges de veu estan desactivats.", wait=True)
            return
        if not self._sending.acquire(blocking=False):   # a send is already in progress
            return
        ev = self._rec_cancel = threading.Event()
        fitxers = []
        try:
            with ML.hold(timeout=AUDIO_LOCK_WAIT_S, cancel=ev) as got:
                if not got:
                    self.log.warning("Voice message: microphone busy, giving up")
                    return
                self._flux_missatge_veu(message, ev, fitxers)
        except Exception:
            self.log.exception("Error in the voice message")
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
            time.sleep(0.25)                           # so the signal does not enter the recording
            ok, motiu, dur, wav = self._gravar(ev)
            fitxers.append(wav)
            self._beep(SND_OFF)
            if ev.is_set():
                self.log.info("Voice message: cancelled during recording")
                return
            if not ok:
                self.log.info("Voice message: no useful recording (%s)", motiu)
                self.speak("El missatge ha quedat massa curt, així que no he enviat res." if motiu == "curt"
                           else "No he sentit cap missatge, així que no he enviat res.", wait=True)
                return
            self.log.info("Voice message recorded: %.1f s (%s)", dur, motiu)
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
            return self._enviar_veu(wav)                # only here (answer "envia") is anything sent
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
        self.log.info("Voice message %s: %s", aid, "enviat" if res.get("ok") else "error " + str(res.get("error", "sense resposta del pont")))
        self.speak("Missatge de veu enviat." if res.get("ok") else "No he pogut enviar el missatge de veu.", wait=True)
