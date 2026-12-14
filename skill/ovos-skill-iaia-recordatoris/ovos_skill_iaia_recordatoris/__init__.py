"""IAIA skill: reminders by date and time spoken in Catalan.

  "Yaya, recorda'm demà a les deu del matí que tinc visita al metge"
  "Yaya, posa'm un recordatori divendres a les cinc de la tarda"

Why our own skill (and not ovos-skill-alerts)
  Checked on the Pi (2026-11-25): alerts does not store the reason in Catalan ("recorda'm el 30 de novembre ... que he de trucar a
  la Maria" leaves it as "recordatori"), does not recognize "recorda'm demà a les deu que ..." (falls to the LLM), confirms with
  wrong phrases ("L'entranda recordatori començarà les disset...") and does not allow a custom sound + phrase at the
  moment of the notice. The timers and alarms of alerts are not touched (only its "recordatori" phrases are disabled).

How it works
  * Reminders are stored in a local JSON (survives OVOS and Pi restarts; uses no MQTT, no app, no internet).
  * A thread inside the skill checks every 2 s whether any is due. Before speaking it marks it as "done" and writes it to disk:
    so each notice is heard ONCE, even if the skill restarts at that very moment.
  * When notifying: first a short sound plays (pw-play, a process that ends before Piper starts speaking) and then
    IAIA says it with its Catalan voice.
  * If the Pi was off or the skill stopped at the moment of the notice, it does NOT sound on startup if the delay is more than
    MAX_RETARD_S (5 min): the one-off stays as "not done" (missed) and the recurring one jumps to the next occurrence.
  * Reminders from the app (create/edit/enable/cancel, repetitions): arrive through the bridge as bus events
    (iaia.reminders.op) and are applied right here, on the same list (ops.py, recurrence.py): a single system.
  * Only what is missing is asked (day, time, or morning/afternoon if the time is ambiguous). The reason is never asked.
  * No advance notices (project decision)."""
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
# the notice sound volume comes from the IAIA general volume (iaia_common.volum, class "avis"; 50 % = 0.22 as before); like IAIA's voice
MAX_RETARD_S = 5 * 60              # if the notice arrives later than this (Pi off or skill stopped), it does NOT sound: it stays as "not done"
CONFIRM_OFF = os.path.join(os.path.dirname(DB_PATH), "confirmacio_off")   # if this file exists: single notice, without listening (emergency switch)
LISTEN_FAILS_MAX = 3               # consecutive listening errors => 10 min without listening (notify only)
KEEP_DAYS = 7                      # done/missed ones are deleted from the file after 7 days
CHECK_S = 2
MAX_ASKS = 2                       # maximum questions for each missing piece of data


def now_local():
    return dt.datetime.now(TZ)


class IaiaRecordatorisSkill(OVOSSkill):
    def initialize(self):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.applied = {}                 # app operations already applied (opid -> result): avoids duplicates
        self.items = self._load()
        self._prune()
        self._save()                       # writes the "take" capability the bridge passes on to the app
        self.add_event("iaia.reminders.op", self._on_op)
        self.add_event("iaia.reminders.test_scale", self._on_scale)
        self.add_event("iaia.reminders.stop_all", self._on_stop_all)
        self._scale, self._scale_until = 1.0, 0.0          # for tests only: divides intervals and limits for a few minutes
        self._q, self._queued = queue.Queue(), set()
        self._listen_fails, self._listen_pause_until = 0, 0.0
        threading.Thread(target=self._worker, name="iaia-recordatoris-avisos", daemon=True).start()
        self._thread = threading.Thread(target=self._loop, name="iaia-recordatoris", daemon=True)
        self._thread.start()
        LOG.info("iaia-recordatoris: %d pending (%s)", len([i for i in self.items if i["state"] == "pending"]), DB_PATH)

    def shutdown(self):
        self._stop.set()
        super().shutdown()

    # ---------- disk ----------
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
        except Exception as e:      # damaged file: a copy is kept and it starts clean
            LOG.error("iaia-recordatoris: cannot read %s (%s); keeping a copy", DB_PATH, e)
            try:
                os.replace(DB_PATH, DB_PATH + ".malmes-%d" % int(now_local().timestamp()))
            except Exception:
                pass
            return []

    def _save(self):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(DB_PATH), prefix=".rec-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"v": 2, "take": True, "items": self.items, "ops": self.applied}, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, DB_PATH)      # atomic write: either the old file or the new one remains, never half
        os.chmod(DB_PATH, 0o600)
        try:                          # notifies the bridge to update the list the app sees (read-only)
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

    # ---------- notice watcher ----------
    def _loop(self):
        while not self._stop.wait(CHECK_S):
            try:
                self._check()
            except Exception:
                LOG.exception("iaia-recordatoris: error while watching the reminders")

    def _sc(self):
        return self._scale if time.time() < self._scale_until else 1.0

    def _on_scale(self, message):
        """Tests only: accelerated time (1-60x, max 30 min). The final times are not touched."""
        try:
            sc = max(1.0, min(60.0, float(message.data.get("scale", 1))))
            self._scale, self._scale_until = sc, time.time() + min(1800.0, float(message.data.get("secs", 300)))
            LOG.warning("iaia-recordatoris: TEST with accelerated time x%s", sc)
        except Exception:
            pass

    def _on_stop_all(self, message):
        """Emergency stop: empties the queue and closes the reminders that were waiting for confirmation."""
        with self._lock:
            n = 0
            for it in self.items:
                if it.get("state") == "awaiting":
                    it["state"] = "done"
                    n += 1
            self._save()
        LOG.warning("iaia-recordatoris: emergency stop, %d reminders closed", n)

    def _check(self):
        """Watcher: NEVER blocks (does not speak or listen). Marks states, stores and passes the attempts to the notice thread queue."""
        now = now_local()
        todo = []
        with self._lock:
            before = [(i["id"], i["state"]) for i in self.items if i["state"] == "pending"]
            new, changed = O.fire_due(self.items, now, MAX_RETARD_S)
            for iid, st in before:
                it = next((x for x in self.items if x["id"] == iid), None)
                if it and it["state"] == "missed":
                    LOG.warning("iaia-recordatoris: reminder not done (overdue without notice): %s", iid)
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
        """One notice at a time (sound, voice and short listen); the rest wait in the queue."""
        while not self._stop.is_set():
            try:
                iid = self._q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                with ML.hold(timeout=100) as got:         # microphone/speaker shared with voice messages and calls
                    if not got:
                        LOG.warning("iaia-recordatoris: microphone still busy; notice %s is made anyway", iid)
                    self._intent(iid)
            except Exception:
                LOG.exception("iaia-recordatoris: error in notice %s", iid)
            finally:
                self._queued.discard(iid)

    def _alerta(self, it):
        """Alert to the family (it only says that no verbal confirmation was received). Only once per occurrence."""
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
            LOG.info("iaia-recordatoris: unconfirmed reminder alert %s", it["id"])
        except Exception:
            LOG.exception("iaia-recordatoris: could not send alert %s", it.get("id"))

    def _listen_enabled(self):
        return not os.path.exists(CONFIRM_OFF) and time.time() >= self._listen_pause_until

    def _intent(self, iid):
        """One notice attempt: sound + reason + question + short listen (get_response). It is marked and stored BEFORE speaking."""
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
        if snap.get("prio") == O.SENSE_REPETIR:             # "Not important": closed BEFORE speaking (never repeated) and not listened to
            with self._lock:
                x = next((i for i in self.items if i["id"] == iid), None)
                if x is not None and x.get("state") == "awaiting":
                    x["state"] = "done"
                    self._save()
            LOG.info("iaia-recordatoris: notice %s (not important, single notice)", iid)
            if snap["attempts"] == 1:
                self._avisa_app(snap)
            self._so(snap.get("snd"))
            try:
                self.speak(P.reminder_sentence(snap.get("reason")), wait=True)
            except Exception:
                LOG.exception("iaia-recordatoris: could not say notice %s", iid)
            return
        listen = self._listen_enabled()
        LOG.info("iaia-recordatoris: notice %s (attempt %d, %s, %s)", iid, snap["attempts"], snap.get("prio", "normal"), "escolta" if listen else "sense escolta")
        if snap["attempts"] == 1:
            self._avisa_app(snap)
        self._so(snap.get("snd"))
        try:
            self.speak(P.reminder_sentence(snap.get("reason")), wait=True)
        except Exception:
            LOG.exception("iaia-recordatoris: could not say notice %s", iid)
        if not listen:
            if os.path.exists(CONFIRM_OFF):                      # emergency switch: previous behavior (a single notice)
                with self._lock:
                    x = next((i for i in self.items if i["id"] == iid), None)
                    if x is not None and x.get("state") == "awaiting":
                        x["state"] = "done"
                        self._save()
            return
        ans = None
        try:
            self.speak("Em pots confirmar que ho has sentit?", wait=True)
            # the core only gives the answer to the session's "converse" skills; a skill that starts the conversation itself
            # (without a previous phrase from the person) must register first, and the listener is notified (sync)
            m = Message("mycroft.mic.listen", {}, {"skill_id": self.skill_id})
            sess = SessionManager.get(m)
            sess.add_converse_handler(self.skill_id)
            m.context["session"] = sess.serialize()
            SessionManager.sync(m)
            ans = self.get_response(num_retries=0, message=m)
            self._listen_fails = 0
        except Exception:
            self._listen_fails += 1
            LOG.exception("iaia-recordatoris: listening error (%d in a row)", self._listen_fails)
            if self._listen_fails >= LISTEN_FAILS_MAX:
                self._listen_pause_until, self._listen_fails = time.time() + 600, 0
                LOG.error("iaia-recordatoris: listening paused 10 min; only notices are repeated")
            return
        ok = CF.is_confirmation(ans or "")
        LOG.info("iaia-recordatoris: answer to %s: %r -> %s", iid, ans, "confirmat" if ok else "no confirmat")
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
        """App operation (create, edit, enable/disable, cancel) sent by the bridge: applied under the lock and answered."""
        op = dict(message.data or {})
        with self._lock:
            res, changed = O.apply_op(self.items, self.applied, op, now_local())
            if changed:
                self._save()
        LOG.info("iaia-recordatoris: operation %s %s -> %s", op.get("op"), op.get("rid"), "ok" if res.get("ok") else res.get("error"))
        self.bus.emit(Message("iaia.reminders.op.result", dict(res, opid=op.get("opid", ""))))

    def _avisa_app(self, it):
        """Notice to the app (shared history): only emits a bus event; the iaia-bridge does the sending.
                It neither blocks nor can make the voice notice fail; the reminder id avoids duplicates."""
        try:
            motiu = P.reason_second_person(it.get("reason") or "").strip().rstrip(".")
            text = "Recordatori: %s." % motiu if motiu else "Tens un recordatori programat per ara."
            self.bus.emit(Message("iaia.app.notify", {"id": "rc-" + it["id"], "category": "reminder", "text": text}))
        except Exception:
            LOG.exception("iaia-recordatoris: could not notify the app")

    @staticmethod
    def _so_path(snd):
        snd = O.norm_snd(snd)
        p = os.path.join(os.path.dirname(__file__), "res", "so", snd + ".wav")
        return p if snd != "defecte" and os.path.exists(p) else SOUND      # if the file is missing, the usual sound

    def _so(self, snd=None):
        """Short blocking sound: when the process ends, Piper can speak without overlapping it."""
        path = self._so_path(snd)
        for cmd in (["pw-play", "--volume", str(VOL.gain("avis")), path], ["aplay", "-q", path]):
            try:
                subprocess.run(cmd, timeout=10, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except Exception as e:
                LOG.warning("iaia-recordatoris: the sound failed with %s: %s", cmd[0], e)

    # ---------- conversations ----------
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
        LOG.info("iaia-recordatoris: new %s for %s (%s)", item["id"], item["when"], sp.reason)
        self.speak(P.confirm_sentence(quan, sp.reason), wait=True)
