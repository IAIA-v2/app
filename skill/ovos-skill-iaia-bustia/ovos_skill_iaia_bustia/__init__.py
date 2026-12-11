"""IAIA "Mailbox" skill: the elderly person asks by voice for their pending voice messages and reminders.

Everything it says comes from the real records (iaia_common.bustia): nothing is invented or passes through an LLM.
Consulting never marks anything as done: only listening to a message and saying "yes, I listened to it" confirms it (never a reminder).

Conversation safety (IAIA has had problems listening or speaking non-stop):
  * a single session at a time (lock) and the microphone is held only DURING each turn (speak/listen/play); between turns
    it is released so a reminder or a family call can get through;
  * at most MAX_TORNS turns and MAX_S seconds; after 2 consecutive turns without a clear answer, it closes;
  * "stop"/"cancel" close at any moment; the listener microphone is ALWAYS given back (finally + timer);
  * emergency switch: create ~/.local/share/iaia-audio/bustia_off."""
import os
import threading
import time

from ovos_bus_client.message import Message
from ovos_workshop.decorators import intent_handler
from ovos_workshop.skills import OVOSSkill

from iaia_common import bustia as BU
from iaia_common import escoltat as ESC
from iaia_common import esdeveniments as ES
from iaia_common import ordres as ORD
from iaia_common import reproductor as RP

from . import miclock as ML

AUDIO_DIR = os.path.expanduser("~/.local/share/iaia-audio")
BUSTIA_OFF = os.path.join(AUDIO_DIR, "bustia_off")
MAX_TORNS = 30
MAX_S = 600
MAX_FALLS = 2                  # consecutive turns without a clear command before closing
LOCK_TORN_S = 120              # maximum wait to take the microphone in a turn (a reminder in progress)
PLAY_MAX_S = 75
MAX_REPLAYS = 3                # consecutive repetitions of the same message


class IaiaBustiaSkill(OVOSSkill):
    def initialize(self):
        self._sessio = threading.Lock()
        self._cancel = threading.Event()
        self.add_event("mycroft.stop", self._on_stop)

    def _on_stop(self, message):
        self._cancel.set()

    # ---------- entry points ----------
    @intent_handler("bustia.intent")
    def handle_bustia(self, message):
        self._obre(message, "bustia")

    @intent_handler("recordatoris.intent")
    def handle_recordatoris(self, message):
        utt = " ".join(message.data.get("utterances", [""])[:1])
        c = ORD.parse(utt)
        self._obre(message, c if c in ("rec", "rec_avui", "rec_proper") else "rec")

    def _obre(self, message, inici):
        if os.path.exists(BUSTIA_OFF):
            self.speak("La bústia està desactivada.", wait=True)
            return
        if not self._sessio.acquire(blocking=False):          # one is already open
            return
        self._cancel.clear()
        try:
            self._sessio_bustia(message, inici)
        except Exception:
            self.log.exception("Mailbox error")
            try:
                self.speak("Hi ha hagut un problema amb la bústia.", wait=True)
            except Exception:
                pass
        finally:
            self._cancel.clear()
            self._sessio.release()

    # ---------- turn utilities ----------
    def _di(self, text):
        if not self._cancel.is_set():
            self.speak(text, wait=True)

    def _escolta(self, message):
        """Listens for ONE answer (without "Yaya"). Returns the text normalized for the interpreter ("" if nothing)."""
        if self._cancel.is_set():
            return ""
        r = (self.get_response(num_retries=0, message=message) or "").strip()
        if r and self._es_allucinacio(r):
            return ""
        self.log.info("Mailbox: understood '%s'", r[:60])
        return r

    def _es_allucinacio(self, text):
        try:
            prompt = (self.config_core.get("stt", {}).get("ovos-stt-plugin-fasterwhisper", {}) or {}).get("initial_prompt", "") or ""
        except Exception:
            prompt = ""
        return ESC.es_allucinacio(text, prompt, extra=("Quin missatge vols enviar?", "Has escoltat el missatge?", "Vols el següent missatge"))

    def _reproduir(self, path):
        muted = RP.mic_mute(self.bus)
        wd = None
        if muted:
            wd = threading.Timer(PLAY_MAX_S + 30, lambda: RP.mic_unmute(self.bus))
            wd.daemon = True
            wd.start()
        try:
            return RP.play_file(path, self._cancel, cls="audio", max_s=PLAY_MAX_S)
        finally:
            if muted:
                RP.mic_unmute(self.bus)
            if wd:
                wd.cancel()
            time.sleep(0.8)

    # ---------- the session ----------
    def _sessio_bustia(self, message, inici):
        t0 = time.time()
        st = {"lista": [], "i": -1, "recs": [], "pos": 0, "mode": None, "repes": 0}
        falls = 0
        cmd = inici
        prompt = None                 # phrase to say before listening for the next command
        for torn in range(MAX_TORNS):
            if self._cancel.is_set():
                break
            if time.time() - t0 > MAX_S:
                self._di("Tanco la bústia.")
                break
            tanca = False
            with ML.hold(timeout=LOCK_TORN_S, cancel=self._cancel) as got:
                if not got:
                    self.log.warning("Mailbox: microphone busy for too long, closing")
                    break
                if cmd is None:                                       # a command must be listened for
                    if prompt:
                        self._di(prompt)
                    r = self._escolta(message)
                    cmd = ORD.parse(r) or self._resp_curta(r)
                    if cmd is None:
                        falls += 1
                        if falls >= MAX_FALLS:
                            self._di("Tanco la bústia. Quan vulguis, torna-la a obrir.")
                            break
                        prompt = "No t'he entès. Pots dir: escolta els missatges, els recordatoris o tanca la bústia."
                    else:
                        falls, prompt = 0, None
                if cmd is not None:
                    cmd, prompt, tanca = self._executa(cmd, st, message)
            if tanca:
                break
            time.sleep(0.5)                                           # the microphone is left free between turns
        self.log.info("Mailbox closed (%.0f s)", time.time() - t0)

    def _resp_curta(self, r):
        """A yes/no answer (e.g. "vale") in a question context."""
        d = ESC.decideix(r)
        return {"si": "si", "no": "no"}.get(d)

    def _executa(self, cmd, st, message):
        """Runs a command inside a turn with the microphone held. Returns (next_command|None, question_phrase|None, close)."""
        pend, antics = BU.missatges()
        prog, pend_rec = BU.recordatoris()
        if st["mode"] == "msgs" and cmd == "si":                 # "yes" to "Do you want the next message?"
            cmd = "seguent"
        if cmd == "tanca":
            self._di("Tanco la bústia.")
            return None, None, True
        if cmd in ("si", "no") and st["mode"] in (None, "oferta"):
            oferta = st.get("oferta", [])
            if cmd == "no":
                self._di("Entesos. Tanco la bústia.")
                return None, None, True
            if len(oferta) == 1:
                return oferta[0], None, False
            return None, "Quina cosa vols: els missatges o els recordatoris?", False
        if cmd == "bustia":
            txt, op = BU.resum(pend, antics, prog, pend_rec)
            st["mode"], st["lista"], st["i"], st["oferta"] = None, [], -1, op
            self._di(txt)
            return None, None, False
        if cmd in ("msgs", "antics"):
            if cmd == "msgs" and not pend:
                if not antics:
                    self._di("Ara mateix no tens cap missatge de veu.")
                    return None, None, False
                self._di("No tens missatges pendents.")
                st["mode"], st["oferta"] = "oferta", ["antics"]
                return None, "Vols escoltar els anteriors?", False
            lista = antics if cmd == "antics" else pend
            if not lista:
                self._di("No tinc cap missatge anterior.")
                return None, None, False
            st["mode"], st["lista"], st["i"] = "msgs", list(lista), 0
            return self._missatge(st, message)
        if cmd in ("primer", "ultim", "seguent", "anterior", "repeteix") and st["mode"] == "msgs":
            n = len(st["lista"])
            if cmd == "primer":
                st["i"] = 0
            elif cmd == "ultim":
                st["i"] = max(range(n), key=lambda k: st["lista"][k].get("t", 0))
            elif cmd == "seguent":
                if st["i"] + 1 >= n:
                    self._di("No hi ha més missatges.")
                    return None, "Vols tornar a la bústia o tancar-la?", False
                st["i"] += 1
            elif cmd == "anterior":
                if st["i"] <= 0:
                    self._di("Aquest és el primer missatge.")
                    return None, "Vols tornar a la bústia o tancar-la?", False
                st["i"] -= 1
            elif cmd == "repeteix":
                st["repes"] += 1
                if st["repes"] > MAX_REPLAYS:
                    self._di("Ja l'he posat unes quantes vegades.")
                    return None, "Vols tornar a la bústia o tancar-la?", False
            return self._missatge(st, message, repeteix=(cmd == "repeteix"))
        if cmd in ("primer", "ultim", "seguent", "anterior", "repeteix") and st["mode"] is None:
            if cmd in ("primer", "ultim", "seguent"):
                return "msgs" if pend else ("antics" if antics else "bustia"), None, False
            self._di("Primer digues quin missatge vols escoltar.")
            return None, None, False
        if cmd in ("rec", "rec_avui", "rec_proper", "continua") or (cmd in ("si", "seguent", "primer") and st["mode"] == "rec"):
            return self._recordatoris(cmd, st, prog, pend_rec)
        if cmd in ("si", "no"):
            if cmd == "no":
                return None, "Vols tornar a la bústia o tancar-la?", False
            return "bustia", None, False
        return None, "Pots dir: escolta els missatges, els recordatoris o tanca la bústia.", False

    # ---------- messages ----------
    def _missatge(self, st, message, repeteix=False):
        it = st["lista"][st["i"]]
        if not repeteix:
            st["repes"] = 0
            self._di(BU.frase_missatge(it))
        ok, err = (False, "cancel·lat") if self._cancel.is_set() else self._reproduir(BU.path_of(it))
        if not ok:
            if err != "cancel·lat":
                self._di("No he pogut reproduir aquest missatge.")
            return None, "Vols tornar a la bústia o tancar-la?", False
        ES.push("played", it["id"])
        self.bus.emit(Message("iaia.audio.spool"))
        if it.get("conf") != "pending":                               # already confirmed (or from before): it is not asked again
            return None, "Vols el següent missatge, tornar a la bústia o tancar-la?", False
        self._di("Has escoltat el missatge?")
        r = self._escolta(message)
        d = ESC.decideix(r)
        self.log.info("Mailbox: message %s -> %s", it["id"], d or ORD.parse(r) or "sense resposta clara")
        if d == "si":
            ES.push("confirm", it["id"])
            self.bus.emit(Message("iaia.audio.spool"))
            it["conf"] = "confirmed"
            self._di("Entesos, ho he apuntat.")
            return None, "Vols el següent missatge, tornar a la bústia o tancar-la?", False
        if d == "repeteix":
            return "repeteix", None, False
        if d == "no":
            self._di("Cap problema, el deixo pendent.")
            return None, "Vols el següent missatge, tornar a la bústia o tancar-la?", False
        c = ORD.parse(r)
        if c in ("seguent", "anterior", "tanca", "bustia", "rec", "rec_avui", "rec_proper", "antics", "msgs", "primer", "ultim"):
            return c, None, False
        return None, "Ho deixo pendent. Vols el següent missatge, tornar a la bústia o tancar-la?", False

    # ---------- reminders ----------
    def _recordatoris(self, cmd, st, prog, pend_rec):
        if cmd == "rec_avui":
            llista = BU.d_avui(prog)
            pr = BU.d_avui(pend_rec)
            if not llista and not pr:
                self._di("Avui no tens cap recordatori programat.")
                return None, "Vols tornar a la bústia o tancar-la?", False
            tots = [(e, True) for e in pr] + [(e, False) for e in llista]
            intro = "Els recordatoris d'avui:"
        elif cmd == "rec_proper":
            if not prog:
                self._di("No tens cap recordatori programat.")
                return None, "Vols tornar a la bústia o tancar-la?", False
            self._di("El pròxim recordatori és " + BU.frase_recordatori(prog[0])[0].lower() + BU.frase_recordatori(prog[0])[1:])
            st["mode"] = "rec"
            return None, "Vols tornar a la bústia o tancar-la?", False
        elif cmd in ("continua", "si", "seguent") and st["mode"] == "rec" and st["recs"]:
            tots, intro = st["recs"], None
        else:
            if not prog and not pend_rec:
                self._di("No tens cap recordatori programat.")
                return None, "Vols tornar a la bústia o tancar-la?", False
            tots = [(e, True) for e in pend_rec] + [(e, False) for e in prog]
            intro = "Tens " + ("" if not pend_rec else BU._plural(len(pend_rec), "recordatori pendent de confirmar", "recordatoris pendents de confirmar")
                               + (" i " if prog else "")) + ("" if not prog else BU._plural(len(prog), "recordatori programat", "recordatoris programats")) + "."
        if intro and cmd != "continua":
            st["pos"] = 0
            self._di(intro)
        st["mode"], st["recs"] = "rec", tots
        tanda = tots[st["pos"]:st["pos"] + BU.PAGINA]
        for e, pendent in tanda:
            if self._cancel.is_set():
                break
            self._di(("Pendent de confirmar, " if pendent else "") + BU.frase_recordatori(e))
        st["pos"] += len(tanda)
        if st["pos"] < len(tots):
            falten = len(tots) - st["pos"]
            return None, f"Encara en tinc {BU.num(falten)} més. Vols que continuï?", False
        st["recs"], st["pos"] = [], 0
        return None, "Vols tornar a la bústia o tancar-la?", False
