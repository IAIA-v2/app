"""Skill de Iaia: recordatoris per data i hora dits per veu en català.

  «Yaya, recorda'm demà a les deu del matí que tinc visita al metge»
  «Yaya, posa'm un recordatori divendres a les cinc de la tarda»

Per què una skill pròpia (i no ovos-skill-alerts)
  Comprovat a la Pi (2026-11-25): alerts no desa el motiu en català («recorda'm el 30 de novembre ... que he de trucar a
  la Maria» el deixa com a «recordatori»), no reconeix «recorda'm demà a les deu que ...» (cau al LLM), confirma amb
  frases incorrectes («L'entranda recordatori començarà les disset...») i no permet so + frase pròpia en el moment de
  l'avís. Els temporitzadors i alarmes d'alerts no es toquen (només se li desactiven les frases de «recordatori»).

Com funciona
  * Els recordatoris es desen en un JSON local (sobreviu a reinicis d'OVOS i de la Pi; no usa MQTT, ni l'app, ni internet).
  * Un fil dins la skill mira cada 2 s si n'hi ha algun vençut. Abans de parlar el marca com a «fet» i ho escriu al disc:
    així cada avís se sent UNA sola vegada, encara que es reiniciï la skill just en aquell moment.
  * En avisar: primer sona un so curt (pw-play, un procés que s'acaba abans que Piper comenci a parlar) i després
    Iaia ho diu amb la seva veu catalana.
  * Si la Pi estava apagada o la skill parada en el moment de l'avís, NO sona en arrencar si el retard és de més de
    MAX_RETARD_S (5 min): el puntual queda com a «no realitzat» (missed) i el recurrent salta a la propera aparició.
  * Recordatoris de l'app (crear/editar/activar/cancel·lar, repeticions): arriben pel pont com a esdeveniments del bus
    (iaia.reminders.op) i s'apliquen aquí mateix, sobre la mateixa llista (ops.py, recurrence.py): un sol sistema.
  * Només es pregunta el que falta (dia, hora, o matí/tarda si l'hora és ambigua). Mai es pregunta pel motiu.
  * Sense avisos anticipats (decisió del projecte).
"""
import datetime as dt
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
import uuid
from zoneinfo import ZoneInfo

from ovos_bus_client.message import Message
from ovos_bus_client.session import SessionManager
from ovos_utils.log import LOG
from ovos_workshop.decorators import intent_handler
from ovos_workshop.skills import OVOSSkill

from . import confirm as CF
from iaia_common import volum as VOL

from . import miclock as ML
from . import ops as O
from . import parser as P

TZ = ZoneInfo("Europe/Madrid")
DB_PATH = os.environ.get("IAIA_RECORDATORIS_DB") or os.path.expanduser("~/.local/share/iaia-recordatoris/recordatoris.json")
SOUND = os.path.join(os.path.dirname(__file__), "res", "avis.wav")
# el volum del so d'avís surt del volum general d'IAIA (iaia_common.volum, classe «avis»; 50 % = 0,22 com abans); igual que la veu de la Iaia
MAX_RETARD_S = 5 * 60              # si l'avís arriba amb més retard (Pi apagada o skill parada), NO sona: queda com a «no realitzat»
CONFIRM_OFF = os.path.join(os.path.dirname(DB_PATH), "confirmacio_off")   # si existeix aquest fitxer: avís d'una sola vegada, sense escoltar (interruptor d'emergència)
LISTEN_FAILS_MAX = 3               # errors d'escolta seguits => 10 min sense escoltar (només avisar)
KEEP_DAYS = 7                      # els fets/perduts s'esborren del fitxer passats 7 dies
CHECK_S = 2
MAX_ASKS = 2                       # preguntes màximes per cada dada que falta


def now_local():
    return dt.datetime.now(TZ)


class IaiaRecordatorisSkill(OVOSSkill):
    def initialize(self):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.applied = {}                 # operacions de l'app ja aplicades (opid -> resultat): evita duplicats
        self.items = self._load()
        self._prune()
        self.add_event("iaia.reminders.op", self._on_op)
        self.add_event("iaia.reminders.test_scale", self._on_scale)
        self.add_event("iaia.reminders.stop_all", self._on_stop_all)
        self._scale, self._scale_until = 1.0, 0.0          # només per a proves: divideix intervals i límits durant uns minuts
        self._q, self._queued = queue.Queue(), set()
        self._listen_fails, self._listen_pause_until = 0, 0.0
        threading.Thread(target=self._worker, name="iaia-recordatoris-avisos", daemon=True).start()
        self._thread = threading.Thread(target=self._loop, name="iaia-recordatoris", daemon=True)
        self._thread.start()
        LOG.info("iaia-recordatoris: %d pendents (%s)", len([i for i in self.items if i["state"] == "pending"]), DB_PATH)

    def shutdown(self):
        self._stop.set()
        super().shutdown()

    # ---------- disc ----------
    def _load(self):
        try:
            with open(DB_PATH, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.applied = d.get("ops") or {}
                return d["items"]
            return d
        except FileNotFoundError:
            return []
        except Exception as e:      # fitxer malmès: es conserva una còpia i es comença net
            LOG.error("iaia-recordatoris: no puc llegir %s (%s); en guardo una còpia", DB_PATH, e)
            try:
                os.replace(DB_PATH, DB_PATH + ".malmes-%d" % int(now_local().timestamp()))
            except Exception:
                pass
            return []

    def _save(self):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(DB_PATH), prefix=".rec-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"v": 2, "items": self.items, "ops": self.applied}, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, DB_PATH)      # escriptura atòmica: o queda el fitxer vell o el nou, mai a mitges
        os.chmod(DB_PATH, 0o600)
        try:                          # avisa al pont perquè actualitzi la llista que veu l'app (només consulta)
            self.bus.emit(Message("iaia.reminders.changed", {}))
        except Exception:
            pass

    def _prune(self):
        lim = now_local() - dt.timedelta(days=KEEP_DAYS)
        with self._lock:
            n = len(self.items)
            self.items = [i for i in self.items if i["state"] in ("pending", "awaiting") or dt.datetime.fromisoformat(i["when"]) > lim]
            if len(self.items) != n:
                self._save()

    # ---------- vigilant d'avisos ----------
    def _loop(self):
        while not self._stop.wait(CHECK_S):
            try:
                self._check()
            except Exception:
                LOG.exception("iaia-recordatoris: error al vigilar els recordatoris")

    def _sc(self):
        return self._scale if time.time() < self._scale_until else 1.0

    def _on_scale(self, message):
        """Només proves: temps accelerats (1-60×, màx. 30 min). Els temps definitius no es toquen."""
        try:
            sc = max(1.0, min(60.0, float(message.data.get("scale", 1))))
            self._scale, self._scale_until = sc, time.time() + min(1800.0, float(message.data.get("secs", 300)))
            LOG.warning("iaia-recordatoris: PROVA amb temps accelerat x%s", sc)
        except Exception:
            pass

    def _on_stop_all(self, message):
        """Aturada d'emergència: buida la cua i dóna per acabats els recordatoris que esperaven confirmació."""
        with self._lock:
            n = 0
            for it in self.items:
                if it.get("state") == "awaiting":
                    it["state"] = "done"
                    n += 1
            self._save()
        LOG.warning("iaia-recordatoris: aturada d'emergència, %d recordatoris tancats", n)

    def _check(self):
        """Vigilant: MAI bloqueja (no parla ni escolta). Marca estats, desa i passa els intents a la cua del fil d'avisos."""
        now = now_local()
        todo = []
        with self._lock:
            before = [(i["id"], i["state"]) for i in self.items if i["state"] == "pending"]
            new, changed = O.fire_due(self.items, now, MAX_RETARD_S)
            for iid, st in before:
                it = next((x for x in self.items if x["id"] == iid), None)
                if it and it["state"] == "missed":
                    LOG.warning("iaia-recordatoris: recordatori no realitzat (vençut sense avisar): %s", iid)
            for it, kind, k in O.due_steps(self.items, now, self._sc()):
                if kind == "expire":
                    O.expire(it, now)
                    changed = True
                elif it["id"] not in self._queued:
                    self._queued.add(it["id"])
                    todo.append(it["id"])
            if changed:
                self._save()
            alerts = [dict(i) for i in self.items if i.get("state") == "unconfirmed" and not i.get("alert_sent")]
        for it in alerts:
            self._alerta(it)
        for iid in todo:
            self._q.put(iid)

    def _worker(self):
        """Un sol avís alhora (so, veu i escolta curta); la resta espera a la cua."""
        while not self._stop.is_set():
            try:
                iid = self._q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                with ML.hold(timeout=100) as got:         # micròfon/altaveu compartit amb els missatges de veu i les trucades
                    if not got:
                        LOG.warning("iaia-recordatoris: el micròfon segueix ocupat; l'avís %s es fa igualment", iid)
                    self._intent(iid)
            except Exception:
                LOG.exception("iaia-recordatoris: error en l'avís %s", iid)
            finally:
                self._queued.discard(iid)

    def _alerta(self, it):
        """Alerta als familiars (només diu que no s'ha rebut confirmació verbal). Una sola vegada per aparició."""
        try:
            it = dict(it)
            it["reason_shown"] = (it.get("reason") or "") if it.get("src") == "app" else P.reason_second_person(it.get("reason") or "")
            title, text = O.alert_texts(it)
            at = int(dt.datetime.fromisoformat(it["when"]).timestamp())
            self.bus.emit(Message("iaia.app.notify", {"id": "rcu-" + it["id"], "category": "reminder", "sub": "unconfirmed",
                                                      "title": title, "text": text, "at": at}))
            with self._lock:
                x = next((i for i in self.items if i["id"] == it["id"]), None)
                if x is not None and not x.get("alert_sent"):
                    x["alert_sent"] = now_local().isoformat()
                    self._save()
            LOG.info("iaia-recordatoris: alerta de recordatori sense confirmar %s", it["id"])
        except Exception:
            LOG.exception("iaia-recordatoris: no he pogut enviar l'alerta %s", it.get("id"))

    def _listen_enabled(self):
        return not os.path.exists(CONFIRM_OFF) and time.time() >= self._listen_pause_until

    def _intent(self, iid):
        """Un intent d'avís: so + motiu + pregunta + escolta curta (get_response). Es marca i es desa ABANS de parlar."""
        now = now_local()
        with self._lock:
            it = next((i for i in self.items if i["id"] == iid), None)
            if it is None or it.get("state") != "awaiting":
                return
            st = [x for x in O.due_steps([it], now, self._sc()) if x[1] == "attempt"]
            if not st:
                return
            O.mark_attempt(it, st[0][2], now)
            self._save()
            snap = dict(it)
        if snap.get("prio") == O.SENSE_REPETIR:             # «No important»: es tanca ABANS de parlar (mai es repeteix) i no s'escolta
            with self._lock:
                x = next((i for i in self.items if i["id"] == iid), None)
                if x is not None and x.get("state") == "awaiting":
                    x["state"] = "done"
                    self._save()
            LOG.info("iaia-recordatoris: avís %s (no important, un sol avís)", iid)
            if snap["attempts"] == 1:
                self._avisa_app(snap)
            self._so(snap.get("snd"))
            try:
                self.speak(P.reminder_sentence(snap.get("reason")), wait=True)
            except Exception:
                LOG.exception("iaia-recordatoris: no he pogut dir l'avís %s", iid)
            return
        listen = self._listen_enabled()
        LOG.info("iaia-recordatoris: avís %s (intent %d, %s, %s)", iid, snap["attempts"], snap.get("prio", "normal"), "escolta" if listen else "sense escolta")
        if snap["attempts"] == 1:
            self._avisa_app(snap)
        self._so(snap.get("snd"))
        try:
            self.speak(P.reminder_sentence(snap.get("reason")), wait=True)
        except Exception:
            LOG.exception("iaia-recordatoris: no he pogut dir l'avís %s", iid)
        if not listen:
            if os.path.exists(CONFIRM_OFF):                      # interruptor d'emergència: comportament d'abans (un sol avís)
                with self._lock:
                    x = next((i for i in self.items if i["id"] == iid), None)
                    if x is not None and x.get("state") == "awaiting":
                        x["state"] = "done"
                        self._save()
            return
        ans = None
        try:
            self.speak("Em pots confirmar que ho has sentit?", wait=True)
            # el nucli només dóna la resposta a les skills «converse» de la sessió; una skill que comença ella la conversa
            # (sense frase prèvia de la persona) s'hi ha d'apuntar abans, i s'avisa el listener (sync)
            m = Message("mycroft.mic.listen", {}, {"skill_id": self.skill_id})
            sess = SessionManager.get(m)
            sess.add_converse_handler(self.skill_id)
            m.context["session"] = sess.serialize()
            SessionManager.sync(m)
            ans = self.get_response(num_retries=0, message=m)
            self._listen_fails = 0
        except Exception:
            self._listen_fails += 1
            LOG.exception("iaia-recordatoris: error d'escolta (%d seguits)", self._listen_fails)
            if self._listen_fails >= LISTEN_FAILS_MAX:
                self._listen_pause_until, self._listen_fails = time.time() + 600, 0
                LOG.error("iaia-recordatoris: escolta pausada 10 min; només es repeteixen els avisos")
            return
        ok = CF.is_confirmation(ans or "")
        LOG.info("iaia-recordatoris: resposta a %s: %r -> %s", iid, ans, "confirmat" if ok else "no confirmat")
        if not ok:
            return
        with self._lock:
            x = next((i for i in self.items if i["id"] == iid), None)
            if x is None or x.get("state") != "awaiting":
                return
            O.confirm(x, now_local())
            self._save()
        try:
            self.speak("D'acord, recordatori confirmat.", wait=True)
        except Exception:
            pass

    def _on_op(self, message):
        """Operació de l'app (crear, editar, activar/desactivar, cancel·lar) enviada pel pont: s'aplica sota el pany i es respon."""
        op = dict(message.data or {})
        with self._lock:
            res, changed = O.apply_op(self.items, self.applied, op, now_local())
            if changed:
                self._save()
        LOG.info("iaia-recordatoris: operació %s %s -> %s", op.get("op"), op.get("rid"), "ok" if res.get("ok") else res.get("error"))
        self.bus.emit(Message("iaia.reminders.op.result", dict(res, opid=op.get("opid", ""))))

    def _avisa_app(self, it):
        """Avís a la app (historial compartit): només emet un esdeveniment al bus; el pont iaia-bridge fa l'enviament.
        No bloqueja ni pot fer fallar l'avís per veu; l'id del recordatori evita duplicats."""
        try:
            motiu = P.reason_second_person(it.get("reason") or "").strip().rstrip(".")
            text = "Recordatori: %s." % motiu if motiu else "Tens un recordatori programat per ara."
            self.bus.emit(Message("iaia.app.notify", {"id": "rc-" + it["id"], "category": "reminder", "text": text}))
        except Exception:
            LOG.exception("iaia-recordatoris: no he pogut avisar la app")

    @staticmethod
    def _so_path(snd):
        snd = O.norm_snd(snd)
        p = os.path.join(os.path.dirname(__file__), "res", "so", snd + ".wav")
        return p if snd != "defecte" and os.path.exists(p) else SOUND      # si falta el fitxer, el so de sempre

    def _so(self, snd=None):
        """So curt, bloquejant: quan acaba el procés, Piper ja pot parlar sense trepitjar-lo."""
        path = self._so_path(snd)
        for cmd in (["pw-play", "--volume", str(VOL.gain("avis")), path], ["aplay", "-q", path]):
            try:
                subprocess.run(cmd, timeout=10, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except Exception as e:
                LOG.warning("iaia-recordatoris: el so ha fallat amb %s: %s", cmd[0], e)

    # ---------- converses ----------
    def _ask(self, question, message):
        self.speak(question, wait=True)
        a = (self.get_response(num_retries=0, message=message) or "").strip()
        return a

    @staticmethod
    def _merge_date(sp, sp2):
        for a in ("rel_days", "weekday", "weekday_next", "explicit_dm", "day_only", "delta"):
            if getattr(sp2, a) is not None and getattr(sp2, a) is not False:
                setattr(sp, a, getattr(sp2, a))
        if sp.hour is None and sp2.hour is not None:
            sp.hour, sp.minute, sp.hour_ambiguous, sp.part = sp2.hour, sp2.minute, sp2.hour_ambiguous, sp2.part

    @staticmethod
    def _merge_time(sp, sp2):
        if sp2.hour is not None:
            sp.hour, sp.minute, sp.hour_ambiguous, sp.part = sp2.hour, sp2.minute, sp2.hour_ambiguous, sp2.part

    @intent_handler("recordatori.intent")
    def handle_recordatori(self, message):
        text = message.data.get("utterance") or ""
        if not text:
            utts = message.data.get("utterances") or []
            text = utts[0] if utts else ""
        sp = P.extract(text)
        now = now_local()
        res = P.resolve(sp, now)
        asks = {"data": 0, "hora": 0, "franja": 0, "passat": 0}
        while True:
            now = now_local()
            if res.past:
                if asks["passat"] >= 1:
                    self.speak("Aquesta data ja ha passat, així que no he guardat el recordatori.", wait=True)
                    return
                asks["passat"] += 1
                a = self._ask("Aquesta data o hora ja ha passat. Digues-me quan vols que t'ho recordi.", message)
                if not a:
                    self.speak("No t'he sentit, així que no he guardat el recordatori.", wait=True)
                    return
                sp2 = P.extract(a, bare_time=False)
                reason = sp.reason
                sp = sp2
                sp.reason = reason
            elif res.need == "data":
                if asks["data"] >= MAX_ASKS:
                    self.speak("No he entès el dia, així que no he guardat el recordatori.", wait=True)
                    return
                asks["data"] += 1
                a = self._ask("Per a quin dia vols el recordatori?", message)
                if not a:
                    self.speak("No t'he sentit, així que no he guardat el recordatori.", wait=True)
                    return
                self._merge_date(sp, P.extract(a, bare_time=True))
            elif res.need == "hora":
                if asks["hora"] >= MAX_ASKS:
                    self.speak("No he entès l'hora, així que no he guardat el recordatori.", wait=True)
                    return
                asks["hora"] += 1
                a = self._ask("A quina hora?", message)
                if not a:
                    self.speak("No t'he sentit, així que no he guardat el recordatori.", wait=True)
                    return
                self._merge_time(sp, P.extract(a, bare_time=True))
            elif res.need == "franja":
                if asks["franja"] >= MAX_ASKS:
                    self.speak("No he entès l'hora, així que no he guardat el recordatori.", wait=True)
                    return
                asks["franja"] += 1
                o1, o2 = res.options[0], res.options[1]
                a = self._ask("Vols dir %s o %s?" % (P.time_text(o1.hour, o1.minute, True), P.time_text(o2.hour, o2.minute, True)), message)
                na = P.norm(a)
                if any(w in na.split() for w in ("mati", "matinada")):
                    sp.hour, sp.hour_ambiguous = o1.hour, False
                elif any(w in na.split() for w in ("tarda", "vesprada", "vespre", "nit")):
                    sp.hour, sp.hour_ambiguous = o2.hour, False
                elif not a:
                    self.speak("No t'he sentit, així que no he guardat el recordatori.", wait=True)
                    return
            else:
                break
            res = P.resolve(sp, now_local())
        when = res.when
        item = {"id": uuid.uuid4().hex[:12], "when": when.isoformat(), "start": when.isoformat(), "reason": sp.reason,
                "created": now_local().isoformat(), "state": "pending", "text": text, "rep": {"freq": "once"}, "enabled": True,
                "rev": 1, "src": "voice"}
        with self._lock:
            self.items.append(item)
            self._save()
        quan = P.quan_text(when, now_local(), sp.delta, weekday=sp.weekday is not None,
                           force_date=sp.explicit_dm is not None or sp.day_only is not None)
        LOG.info("iaia-recordatoris: nou %s per %s (%s)", item["id"], item["when"], sp.reason)
        self.speak(P.confirm_sentence(quan, sp.reason), wait=True)
