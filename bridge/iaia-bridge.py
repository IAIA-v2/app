#!/usr/bin/env python3
"""iaia-bridge: MQTT <-> OVOS message bus bridge (IAIA Raspberry Pi).

What it does
  * Publishes the device status (retained) on  <prefix>/<device_id>/status
      {"online": true, "ts": 1731930000, "ver": "0.1"}   every 30 s (heartbeat).
    If the bridge dies or the network drops, the broker publishes {"online": false}
    (Last Will), so the app shows "Inactive".
  * Listens on  <prefix>/<device_id>/cmd  for {"id","type":"say","text"} and makes
    IAIA say it aloud by emitting a `speak` message on the OVOS bus.
  * Call: {"type":"ask","text":...} -> IAIA says the text, listens for ONE answer and returns it
    (ack stages: received, said, listening, reply{text}). Needs the ovos-skill-iaia-familia skill.
  * Ping: {"type":"ping"} -> answers {"stage":"pong","ok":true,"bus":...,"ver":...} without speaking.
  * Answers on  <prefix>/<device_id>/ack: first {"stage":"received"} and, when
    it finishes speaking, {"stage":"said","ok":true}.

Security
  * Does NOT expose the OVOS bus to the Internet: the bridge only makes an OUTGOING connection to the broker.
  * Credentials live in ~/.config/iaia-bridge.json (chmod 600), never in the repo.
    Template:
      {"host": "<BROKER_HOST>", "port": 8883, "tls": true,
       "username": "<USER>", "password": "<PASSWORD>",
       "device_id": "IAIA-XXXX-XXXX", "prefix": "iaia"}"""
import datetime as dt
import collections
import json
import os
import queue
import re
import signal
import sys
import threading
import time

import paho.mqtt.client as mqtt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import iaia_audio as AUD
from iaia_common import esdeveniments as EVT
from iaia_common import volum as VOL     # voice messages (storage and chunks); switch: ~/.local/share/iaia-audio/audio_off
from ovos_bus_client import Message, MessageBusClient

VERSION = "0.4"
CONF_PATH = os.path.expanduser(os.environ.get("IAIA_BRIDGE_CONF", "~/.config/iaia-bridge.json"))
HEARTBEAT_S = 30
MAX_CHARS = 300
SPEAK_TIMEOUT_S = 45
ACCEPT_TIMEOUT_S = 4      # the iaia-familia skill must answer within this time
START_TIMEOUT_S = 8       # after the trigger phrase, the skill must start within this time
TRIGGER_UTTERANCE = "inicia la trucada de la família"   # must match locale/ca-ES/intents/trucada.intent of the skill
REPLY_TIMEOUT_S = 60      # maximum time waiting for the person's answer

with open(CONF_PATH) as f:
    CONF = json.load(f)
DEVICE_ID = CONF["device_id"]
PREFIX = CONF.get("prefix", "iaia")
T_STATUS = f"{PREFIX}/{DEVICE_ID}/status"
T_CMD = f"{PREFIX}/{DEVICE_ID}/cmd"
T_ACK = f"{PREFIX}/{DEVICE_ID}/ack"
T_HISTORY = f"{PREFIX}/{DEVICE_ID}/history"        # Pi -> app, retained (shared history)
T_MESSAGES = f"{PREFIX}/{DEVICE_ID}/messages"     # Pi -> app: voluntary messages (issue #7)
APP_ACK_WAIT_S = 5        # time waiting for the app to confirm receipt of a voluntary message
DUP_WINDOW_S = 30         # the same text is not resent within this window
MSG_MAX_CHARS = 500
# Shared history (issue #7). Only the Pi writes it; it is kept in a local file (600) and,
# only if "history_publish" is true in the config, published retained on iaia/<id>/history.
HISTORY_MAX = 30                          # last 30 messages
HISTORY_TTL_S = 7 * 24 * 3600             # expiry: 7 days


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---- Text -> Piper-friendly sentence (same rules learned in the project) ----
def prepare_for_tts(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]
    text = re.sub(r"(\d+)\.(\d+)", r"\1 coma \2", text)   # 20.8 -> "20 coma 8" (the dot is read as a thousands separator)
    if text and text[-1] not in ".!?":
        text += "."                                       # without a final period Piper may end with an audible "rrrr"
    return text


# ---- OVOS bus ----
bus = MessageBusClient()
bus.run_in_thread()
audio_done = threading.Event()
bus.on("recognizer_loop:audio_output_end", lambda m: audio_done.set())
speak_lock = threading.Lock()   # one sentence at a time


def bus_ok() -> bool:
    ev = getattr(bus, "connected_event", None)
    return bool(ev.is_set()) if ev is not None else True


def _speak(text: str) -> None:
    audio_done.clear()
    bus.emit(Message("speak", {"utterance": prepare_for_tts(text), "lang": "ca-es", "expect_response": False}))
    if not audio_done.wait(SPEAK_TIMEOUT_S):
        raise TimeoutError("Iaia no confirmó el final de la locución")


def say(text: str) -> None:
    with speak_lock:
        _speak(text)


# ---- call: say, listen and return the answer (needs the ovos-skill-iaia-familia skill) ----
asks = {}                      # id -> Queue of skill events


def _on_familia(name):
    def handler(m):
        q = asks.get(m.data.get("id"))
        if q is not None:
            q.put((name, m.data))
    return handler


for _n in ("accepted", "started", "spoken", "listening", "reply"):
    bus.on(f"iaia.familia.{_n}", _on_familia(_n))


def _wait_event(q, want, timeout):
    end = time.time() + timeout
    while True:
        left = end - time.time()
        if left <= 0:
            raise queue.Empty
        name, data = q.get(timeout=left)
        if name == want or (name == "reply" and not data.get("ok", True)):
            return name, data


def ask(mid: str, text: str) -> None:
    """Says the message, listens for an answer and publishes it. Keeps the voice lock for the whole call."""
    with speak_lock:
        q = queue.Queue(); asks[mid] = q
        try:
            bus.emit(Message("iaia.familia.ask", {"id": mid, "text": prepare_for_tts(text)}))
            try:
                name, d = _wait_event(q, "accepted", ACCEPT_TIMEOUT_S)
                if name == "reply":
                    return ack(mid, stage="reply", ok=False, error=d.get("error", "Error en la skill"))
            except queue.Empty:
                log("The iaia-familia skill did not answer: saying the message without listening")
                _speak(text)
                ack(mid, stage="said", ok=True)
                return ack(mid, stage="reply", ok=False, error="Iaia ha dicho el mensaje, pero no puede escuchar: falta instalar la skill iaia-familia.")
            # The skill can only capture the answer if ovos-core dispatches an intent to it:
            # we send the trigger phrase as if it were a voice command.
            bus.emit(Message("recognizer_loop:utterance", {"utterances": [TRIGGER_UTTERANCE], "lang": "ca-ES"},
                             {"source": "audio", "destination": "skills", "client_name": "iaia-bridge"}))
            try:
                _wait_event(q, "started", START_TIMEOUT_S)
            except queue.Empty:
                bus.emit(Message("iaia.familia.cancel", {"id": mid}))
                log("The skill did not receive the trigger intent: saying the message without listening")
                _speak(text)
                ack(mid, stage="said", ok=True)
                return ack(mid, stage="reply", ok=False, error="Iaia ha dicho el mensaje, pero no pudo ponerse a escuchar (la orden interna no llegó a la skill).")
            name, d = _wait_event(q, "spoken", SPEAK_TIMEOUT_S)
            if name == "reply":
                return ack(mid, stage="reply", ok=False, error=d.get("error", "Error en la skill"))
            ack(mid, stage="said", ok=True)
            name, d = _wait_event(q, "listening", 5)
            if name == "reply":
                return ack(mid, stage="reply", ok=False, error=d.get("error", "Error en la skill"))
            ack(mid, stage="listening", ok=True)
            name, d = _wait_event(q, "reply", REPLY_TIMEOUT_S)
            if d.get("ok", True):
                ack(mid, stage="reply", ok=True, text=str(d.get("text", "")))
            else:
                ack(mid, stage="reply", ok=False, error=d.get("error", "Error en la skill"))
        except queue.Empty:
            ack(mid, stage="reply", ok=False, error="La Iaia no terminó la llamada a tiempo.")
        finally:
            asks.pop(mid, None)


# ---- MQTT ----
def make_client() -> mqtt.Client:
    cid = f"iaia-bridge-{DEVICE_ID}"
    transport = CONF.get("transport", "tcp")           # "tcp" (8883/1883) or "websockets" (e.g. 443 behind a proxy)
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid, transport=transport)   # paho-mqtt >= 2
    except AttributeError:
        return mqtt.Client(client_id=cid, transport=transport)                                      # paho-mqtt 1.x


client = make_client()
if CONF.get("username"):
    client.username_pw_set(CONF["username"], CONF.get("password"))
if CONF.get("tls", True):
    client.tls_set()   # validate the broker certificate with the system CAs
if CONF.get("transport") == "websockets":
    client.ws_set_options(path=CONF.get("ws_path", "/mqtt"))
client.reconnect_delay_set(min_delay=1, max_delay=int(CONF.get("reconnect_max_s", 120)))
client.will_set(T_STATUS, json.dumps({"online": False, "ts": int(time.time())}), qos=1, retain=True)


# ---- Pi telemetry ("System status" section of the app) ----
# It goes inside the heartbeat (status, retained, every 30 s) and never through the message history.
SYS_SERVICES = ("ovos-messagebus", "ovos-skills", "ovos-listener", "ovos-audio", "ovos-phal")
last_sys = {}


def _svc_state(name):
    try:
        import subprocess
        r = subprocess.run(["systemctl", "--user", "is-active", name], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "active"
    except Exception:
        return None


def sys_snapshot():
    snap = {"ts": int(time.time())}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            snap["temp"] = round(int(f.read().strip()) / 1000.0, 1)
    except Exception:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for ln in f:
                k, v = ln.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
        snap["ram"] = {"total": mem["MemTotal"], "used": mem["MemTotal"] - mem["MemAvailable"]}
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        total = st.f_blocks * st.f_frsize
        snap["disk"] = {"total": total, "used": total - st.f_bavail * st.f_frsize}
    except Exception:
        pass
    try:
        with open("/proc/uptime") as f:
            snap["up"] = int(float(f.read().split()[0]))
    except Exception:
        pass
    snap["svc"] = {n: _svc_state(n) for n in SYS_SERVICES}
    return snap


def publish_status(light=False):
    global last_sys
    try:
        if not (light and last_sys):                   # light: only the volume changed; services are not recomputed
            last_sys = sys_snapshot()
    except Exception as e:
        log("Telemetry error", e)
    payload = {"online": bus_ok(), "ts": int(time.time()), "ver": VERSION}
    payload["vol"] = VOL.get()                         # IAIA general volume (real value applied and stored on the Pi)
    if last_sys:
        payload["sys"] = last_sys
    client.publish(T_STATUS, json.dumps(payload), qos=1, retain=True)


# ---- Real reminders from the Pi ("Reminders" section of the app, read-only) ----
REM_PATH = os.path.expanduser("~/.local/share/iaia-recordatoris/recordatoris.json")
REM_KEEP_DONE = 20
rem_mtime = 0


def reminders_snapshot():
    """List as stored by the skill (not inferred from the history). Pending ones and the latest done ones."""
    try:
        with open(REM_PATH, encoding="utf-8") as f:
            d = json.load(f)
        items = d["items"] if isinstance(d, dict) else d
        can_take = isinstance(d, dict) and d.get("take") is True      # written by skills that support "take"
        upd = int(os.path.getmtime(REM_PATH))
    except FileNotFoundError:
        return {"upd": int(time.time()), "items": []}
    except Exception as e:
        log("Unreadable reminders:", e)
        return None
    try:
        from ovos_skill_iaia_recordatoris import parser as P
        speak2 = P.reason_second_person
    except Exception:
        speak2 = lambda t: t
    out = []
    for i in items:
        try:
            if i.get("state") == "cancelled" or str(i.get("id", "")).startswith("e2e-"):   # cancelled ones and internal tests are not published
                continue
            raw = i.get("reason") or ""
            reason = (raw if i.get("src") == "app" else speak2(raw) or "").strip()      # voice-created ones are shown in the second person
            out.append({"id": i["id"], "when": i["when"], "reason": reason[:200], "state": i["state"], "fired": i.get("fired_at", ""),
                        "rep": i.get("rep") or {"freq": "once"}, "enabled": i.get("enabled", True), "rev": i.get("rev", 1),
                        "src": i.get("src", "voice"), "snd": i.get("snd") if i.get("snd") in SND_IDS else "defecte", "prio": i.get("prio") if i.get("prio") in ("normal", "important", "molt", "no") else "normal",
                        "attempts": i.get("attempts", 0), "confirmed": i.get("confirmed_at", ""), "alert": bool(i.get("alert_sent")), "series": i.get("series", ""), "start": i.get("start", i["when"]),
                        "taken_by": str(i.get("taken_by") or "")[:30], "taken_at": i.get("taken_at", "")})
        except Exception:
            continue
    pend = sorted([i for i in out if i["state"] == "pending"], key=lambda i: i["when"])
    done = sorted([i for i in out if i["state"] != "pending"], key=lambda i: i["when"], reverse=True)[:REM_KEEP_DONE]
    return {"upd": upd, "take": can_take, "items": pend + done}


def ack(mid, **kw):
    client.publish(T_ACK, json.dumps({"id": mid, **kw}), qos=1)
    hist_on_ack(mid, kw)


# ---- Shared history (issue #7) ----
HISTORY_PATH = os.path.expanduser(CONF.get("history_path", "~/.local/state/iaia-bridge/history.json"))
HISTORY_PUBLISH = bool(CONF.get("history_publish", False))   # False = only stored on the Pi, NOT published to the broker
hist_lock = threading.Lock()
hist_items = []           # newest first: {id, kind: call|say|voluntary, text, t, from, state, reply, source, err}


SEP_TTL_S = 30 * 24 * 3600           # own histories: technical alerts and reminder notices (they do not take room from the 30 messages)
SEP_MAX = 30                         # maximum per section
SYS_ALERT_TTL_S, SYS_ALERT_MAX = SEP_TTL_S, SEP_MAX


def _bucket(i):
    """Each section of the app has its own history: "system" (System status), "reminder" (Reminders > Done)
        and the rest (Recent messages: conversations, voluntary messages and timer notices)."""
    if i.get("kind") == "alert" and i.get("category") in ("system", "reminder"):
        return i["category"]
    return "msg"


def _is_sys_alert(i):
    return _bucket(i) == "system"


def _hist_prune_locked():
    now = time.time()
    n0 = len(hist_items)
    keep = []
    for b, ttl, mx in (("msg", HISTORY_TTL_S, HISTORY_MAX), ("system", SEP_TTL_S, SEP_MAX), ("reminder", SEP_TTL_S, SEP_MAX)):
        keep += [i for i in hist_items if _bucket(i) == b and i.get("t", 0) >= now - ttl][:mx]
    # an audio without a file can no longer be played: it is not kept or published (a margin is left for those being saved)
    keep = [i for i in keep if not (i.get("kind") == "audio" and now - i.get("t", now) > 120 and not AUD.exists(i["id"]))]
    kept_ids = {i["id"] for i in keep}
    for i in hist_items:                                  # the file of an expired audio is deleted together with its message
        if i.get("kind") == "audio" and i["id"] not in kept_ids:
            AUD.delete(i["id"])
    hist_items[:] = sorted(keep, key=lambda i: i.get("t", 0), reverse=True)
    return len(hist_items) != n0


def hist_load():
    try:
        with open(HISTORY_PATH) as f:
            data = json.load(f)
        with hist_lock:
            hist_items[:] = [i for i in data.get("items", []) if isinstance(i, dict) and i.get("id")]
            hist_items.sort(key=lambda i: i.get("t", 0), reverse=True)
            _hist_prune_locked()
        log("History loaded:", len(hist_items), "messages")
    except FileNotFoundError:
        pass
    except Exception as e:
        log("Unreadable history, starting empty:", e)


def _hist_save_locked():
    os.makedirs(os.path.dirname(HISTORY_PATH), exist_ok=True)
    tmp = HISTORY_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"v": 1, "items": hist_items}, f, ensure_ascii=False)
    os.replace(tmp, HISTORY_PATH)


def scan_unconfirmed():
    """Reminders "without confirmation" in the store: guarantees ONE alert per occurrence even if the bus event was lost
        (bridge stopped, restart). Deduplicates by id (`rcu-<id>`) with the seen-notices file."""
    try:
        with open(REM_PATH, encoding="utf-8") as f:
            d = json.load(f)
        items = d["items"] if isinstance(d, dict) else d
        from ovos_skill_iaia_recordatoris import ops as O, parser as P
        if not hasattr(O, "alert_texts"):
            return                                   # skill version without spoken confirmation
    except Exception:
        return
    for i in items:
        try:
            if i.get("state") != "unconfirmed":
                continue
            if time.time() - dt.datetime.fromisoformat(i["when"]).timestamp() > 6 * 24 * 3600:
                continue
            j = dict(i, reason_shown=(i.get("reason") or "") if i.get("src") == "app" else P.reason_second_person(i.get("reason") or ""))
            title, text = O.alert_texts(j)
            threading.Thread(target=notify_app, args=("reminder", text, "rcu-" + i["id"],
                             {"title": title, "sub": "unconfirmed", "at": int(dt.datetime.fromisoformat(i["when"]).timestamp())}), daemon=True).start()
        except Exception as e:
            log("scan_unconfirmed:", e)


def hist_publish():
    """Publishes the retained history (QoS 1). Only if history_publish is enabled in the config."""
    if not HISTORY_PUBLISH or not client.is_connected():
        return
    with hist_lock:
        _hist_prune_locked()
        body = {"v": 1, "ts": int(time.time()), "items": [i for i in hist_items if not str(i.get("id", "")).startswith("e2e-")]}   # e2e-*: tests, not published
    if last_sys:
        body["sys"] = last_sys                        # latest technical data: they survive the heartbeat's "offline"
    rem = reminders_snapshot()
    if rem is not None:
        body["reminders"] = rem
    client.publish(T_HISTORY, json.dumps(body, ensure_ascii=False), qos=1, retain=True)


def hist_add(item):
    item.setdefault("t", int(time.time()))
    with hist_lock:
        hist_items[:] = [i for i in hist_items if i.get("id") != item["id"]]
        hist_items.insert(0, item)
        _hist_prune_locked()
        _hist_save_locked()
    hist_publish()


def hist_update(mid, **kw):
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == mid), None)
        if not it:
            return False
        it.update({k: v for k, v in kw.items() if v is not None})
        _hist_save_locked()
    hist_publish()
    return True


def hist_on_ack(mid, kw):
    """Turns the final acks of app commands into history state."""
    st = kw.get("stage")
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == mid), None)
        kind = it.get("kind") if it else None
    if kind == "call" and st == "reply":
        if kw.get("ok") and str(kw.get("text", "")).strip():
            hist_update(mid, state="replied", reply=str(kw["text"])[:MSG_MAX_CHARS])
        elif kw.get("ok"):
            hist_update(mid, state="noreply")
        else:
            hist_update(mid, state="failed", err=str(kw.get("error", ""))[:200])
    elif kind == "say" and st == "said":
        hist_update(mid, state="said" if kw.get("ok") else "failed", err=None if kw.get("ok") else str(kw.get("error", ""))[:200])


def _from(cmd):
    return " ".join(str(cmd.get("from", "")).split())[:40]


hist_load()


# ---- Voluntary messages from the elderly person to the app (issue #7) ----
# Real delivery states (never considered received just because the broker accepted it):
#   published = the broker confirmed the publication (PUBACK)    delivered = the app also confirmed receipt
app_waiters = {}          # message id -> Event, set by the app ack (cmd {"type":"msg_ack","id":...})
recent_sent = {}          # normalized text -> time of the last send (anti-duplicates)
send_lock = threading.Lock()


def send_to_app(texto, source="iaia_voluntary", mid=None, tipo="message", category=None, extra=None):
    """Publishes the message on iaia/<id>/messages. Returns (published_to_broker, id, error)."""
    mid = mid or f"m{int(time.time() * 1000):x}"
    if not client.is_connected():
        log("ERROR send_to_app: no MQTT connection")
        return False, mid, "Sin conexión con el broker"
    payload = {"id": mid, "type": tipo, "source": source, "text": str(texto), "ts": int(time.time())}
    if category:
        payload["category"] = category                 # timer | reminder | system (notices, issue #9)
    if extra:
        payload.update({k: v for k, v in extra.items() if k in ("title", "sub", "at")})   # unconfirmed reminder alert
    try:
        res = client.publish(T_MESSAGES, json.dumps(payload, ensure_ascii=False), qos=1, retain=False)
        if res.rc != mqtt.MQTT_ERR_SUCCESS:
            log("ERROR send_to_app: rc", res.rc)
            return False, mid, f"Error MQTT {res.rc}"
        res.wait_for_publish(timeout=5)
        if not res.is_published():
            log("ERROR send_to_app: the broker did not confirm the publication")
            return False, mid, "El broker no confirmó la publicación"
        log("send_to_app: published and confirmed by the broker", mid, source)
        return True, mid, ""
    except Exception as e:
        log("ERROR send_to_app:", e)
        return False, mid, str(e)


def _do_app_send(data):
    sid = str(data.get("id", ""))
    text = str(data.get("text", "")).strip()[:MSG_MAX_CHARS]
    source = str(data.get("source", "iaia_voluntary"))

    def done(**kw):
        bus.emit(Message("iaia.app.sent", {"id": sid, **kw}))

    if not text or not any(ch.isalnum() for ch in text):
        return done(ok=False, stage="rejected", error="Mensaje vacío")
    key = " ".join(text.lower().split())
    with send_lock:
        now = time.time()
        for k in [k for k, t in recent_sent.items() if now - t > DUP_WINDOW_S]:
            recent_sent.pop(k, None)
        if key in recent_sent:
            log("Duplicate message ignored")
            return done(ok=False, stage="rejected", error="duplicat")
        recent_sent[key] = now
        ev = threading.Event(); app_waiters[sid] = ev
    try:
        published, mid, err = send_to_app(text, source=source, mid=sid or None)
        if not published:
            with send_lock:
                recent_sent.pop(key, None)      # the attempt failed: allow a retry
            return done(ok=False, stage="failed", error=err)
        if ev.wait(APP_ACK_WAIT_S):
            log("The app confirmed receipt", mid)
            hist_add({"id": mid, "kind": "voluntary", "source": source, "text": text, "from": "", "state": "delivered"})
            return done(ok=True, stage="delivered")
        log("Published, but the app has not confirmed receipt within", APP_ACK_WAIT_S, "s")
        hist_add({"id": mid, "kind": "voluntary", "source": source, "text": text, "from": "", "state": "published"})
        return done(ok=True, stage="published")
    finally:
        app_waiters.pop(sid, None)


def on_app_send(message):
    threading.Thread(target=_do_app_send, args=(dict(message.data),), daemon=True).start()


bus.on("iaia.app.send", on_app_send)


# ---- Notices and alerts to the app (issue #9) ----
# Categories: timer (timer finished), reminder (reminder), system (system alert).
# Every notice is ALWAYS stored first in the local history (kind "alert"): if MQTT is down it stays "pending" and is
# published when the connection returns (the retained history is republished on on_connect and pending ones are resent live).
# Live sending (topic messages + app msg_ack) is an extra for the immediate notice; it never blocks the local voice.
STATE_DIR = os.path.expanduser("~/.local/state/iaia-bridge")
SEEN_PATH = os.path.join(STATE_DIR, "avisos-vistos.json")
MON_PATH = os.path.join(STATE_DIR, "monitor-estado.json")
CATEGORIES = ("timer", "reminder", "system")
notif_lock = threading.Lock()
notif_seen = {}               # id -> time; anti-duplicates also after restarting the bridge


def _load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


notif_seen.update(_load_json(SEEN_PATH, {}))


def notify_app(category, text, nid, extra=None):
    """Stores the notice in the shared history and sends it to the app if there is a connection. Returns the final state."""
    text = " ".join(str(text).split())[:MSG_MAX_CHARS]
    nid = str(nid)
    if category not in CATEGORIES or not text:
        log("Notice rejected (invalid category or text):", category)
        return "rejected"
    with notif_lock:
        now = time.time()
        for k in [k for k, t in notif_seen.items() if now - t > HISTORY_TTL_S]:
            notif_seen.pop(k, None)
        if nid in notif_seen:
            log("Duplicate notice ignored:", nid)
            return "duplicate"
        notif_seen[nid] = now
        _save_json(SEEN_PATH, notif_seen)
    item = {"id": nid, "kind": "alert", "category": category, "source": "iaia_alert", "text": text, "from": "", "state": "pending"}
    if extra:
        item.update({k: v for k, v in extra.items() if k in ("title", "sub", "at") and v})
    hist_add(item)                                     # persistent; republished on its own when MQTT returns
    return _push_alert(item)


def _push_alert(item):
    nid = item["id"]
    if not client.is_connected():
        log("Notice stored, pending send (no MQTT):", nid)
        return "pending"
    ev = threading.Event()
    app_waiters[nid] = ev
    try:
        published, _, err = send_to_app(item["text"], source="iaia_alert", mid=nid, tipo="alert", category=item["category"],
                                              extra={k: item.get(k) for k in ("title", "sub", "at")})
        if not published:
            log("Pending notice:", nid, err)
            return "pending"
        state = "delivered" if ev.wait(APP_ACK_WAIT_S) else "published"
        hist_update(nid, state=state)
        log("Notice", item["category"], state, nid)
        return state
    finally:
        app_waiters.pop(nid, None)


def flush_pending_alerts():
    """After MQTT is back: resends live the notices that stayed pending (the app deduplicates them by id)."""
    with hist_lock:
        pend = [dict(i) for i in hist_items if i.get("kind") == "alert" and i.get("state") == "pending"]
    for it in reversed(pend):
        _push_alert(it)


def on_app_notify(message):
    d = message.data
    threading.Thread(target=notify_app, args=(d.get("category", ""), d.get("text", ""), d.get("id") or f"n{int(time.time() * 1000):x}",
                           {k: d.get(k) for k in ("title", "sub", "at")}),
                     daemon=True).start()


bus.on("iaia.app.notify", on_app_notify)
bus.on("iaia.reminders.changed", lambda m: threading.Thread(target=hist_publish, daemon=True).start())

# -- timers: the bridge sees when one is created (spoken duration) and when it expires (expired_timer dialog of ovos-skill-alerts).
#    If the timer is cancelled, the skill says nothing on expiry, so there is no notice.
timers_made = []              # [(expected expiry time, duration text)]


def _on_timer_created(m):
    txt = str(m.data.get("duration") or "").strip()
    if not txt:
        return
    try:
        from ovos_date_parser import extract_duration
        td = extract_duration(txt, "ca-es")[0]
        secs = td.total_seconds() if td else 0
    except Exception:
        secs = 0
    if secs > 0:
        timers_made.append((time.time() + secs, re.sub(r"^de\s+", "", txt)))
        del timers_made[:-20]


def _on_speak_dialog(m):
    meta = m.data.get("meta") or {}
    if meta.get("dialog") != "expired_timer":
        return
    now = time.time()
    best = None
    for t in list(timers_made):
        if now - t[0] > 120:
            timers_made.remove(t)                      # timer cancelled or already past
        elif abs(t[0] - now) <= 15 and (best is None or abs(t[0] - now) < abs(best[0] - now)):
            best = t
    if best:
        timers_made.remove(best)
        text = f"El temporitzador de {best[1]} ha finalitzat."
    else:
        text = "El temporitzador ha finalitzat."
    nid = f"tm{int(now // 90)}{abs(hash(text)) % 100000}"      # the skill repeats the dialog every 20 s: same 90 s window = same notice
    threading.Thread(target=notify_app, args=("timer", text, nid), daemon=True).start()


bus.on("ovos-skill-alerts.openvoiceos:create_timer", _on_timer_created)
bus.on("speak", _on_speak_dialog)
bus.on("ovos.utterance.speak", _on_speak_dialog)

# -- light watcher for important errors (a single thread, no new services) --
MON = CONF.get("monitor", {}) if isinstance(CONF.get("monitor"), dict) else {}
MON_ENABLED = bool(MON.get("enabled", True))
MON_INTERVAL_S = float(MON.get("interval_s", 60))
MON_GRACE_S = float(MON.get("grace_s", 180))          # nothing is watched after the bridge starts (OVOS startup is slow)
MQTT_MIN_S = float(MON.get("mqtt_min_s", 120))      # MQTT outages shorter than this are not reported
MON_REPEAT_S = float(MON.get("repeat_s", 12 * 3600))  # if the same incident is still active, a single reminder every 12 h
SERVICES = {"ovos-messagebus": "el bus de missatges", "ovos-skills": "les habilitats d'IAIA", "ovos-listener": "el reconeixement de veu",
            "ovos-audio": "la síntesi de veu", "ovos-phal": "el maquinari (PHAL)"}
TEMP_MAX_C, DISK_MAX_PCT = 80.0, 90.0
ERR_WINDOW_S, ERR_MAX = 600, 5                          # 5 real STT/TTS errors in 10 min = persistent failure
LOG_DIR = os.path.expanduser("~/.local/state/mycroft")
STT_RX = re.compile(r"- ERROR - .*(Failed to open microphone|stt|transcri)", re.I)
TTS_RX = re.compile(r"- ERROR - .*(tts|piper|aplay|pw-play|playback)", re.I)
sim = {}                      # controlled test simulation: key -> (value, expiry)   (iaia.monitor.sim event)
mon_state = _load_json(MON_PATH, {})   # key -> {"active": bool, "sent": ts}
mon_bad = {}                  # key -> consecutive bad checks
mon_ok = {}                   # key -> consecutive good checks
outage = {"since": None}


def _sim(key, real):
    v = sim.get(key)
    if v and v[1] > time.time():
        return v[0]
    return real


def _svc_active(name):
    try:
        import subprocess
        r = subprocess.run(["systemctl", "--user", "is-active", name], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "active"
    except Exception:
        return True            # if it cannot be checked, no alert is raised


def _temp_c():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000.0
    except Exception:
        return 0.0


def _disk_pct():
    try:
        st = os.statvfs("/")
        return 100.0 * (1 - st.f_bavail / st.f_blocks)
    except Exception:
        return 0.0


def _recent_errors(fname, rx):
    """Real errors from the last log lines within the last ERR_WINDOW_S seconds."""
    try:
        path = os.path.join(LOG_DIR, fname)
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400000))
            lines = f.read().decode("utf-8", "ignore").splitlines()
    except Exception:
        return 0
    lim = time.time() - ERR_WINDOW_S
    n = 0
    for ln in lines[-3000:]:
        if "ERROR" not in ln or not rx.search(ln):
            continue
        try:
            if time.mktime(time.strptime(ln[:19], "%Y-%m-%d %H:%M:%S")) >= lim:
                n += 1
        except Exception:
            pass
    return n


def _mon_update(key, bad, text, need_bad=3, need_ok=3):
    """Fires ONE alert when the condition holds for need_bad consecutive checks; re-arms after need_ok good checks."""
    st = mon_state.setdefault(key, {"active": False, "sent": 0})
    if bad:
        mon_ok[key] = 0
        mon_bad[key] = mon_bad.get(key, 0) + 1
        due = mon_bad[key] >= need_bad and (not st["active"] or time.time() - st["sent"] > MON_REPEAT_S)
        if due:
            st["active"], st["sent"] = True, time.time()
            _save_json(MON_PATH, mon_state)
            notify_app("system", text, f"sys-{key}-{int(time.time())}")
    else:
        mon_bad[key] = 0
        mon_ok[key] = mon_ok.get(key, 0) + 1
        if st["active"] and mon_ok[key] >= need_ok:
            st["active"] = False
            _save_json(MON_PATH, mon_state)


def monitor_once():
    for svc, nom in SERVICES.items():
        up = _svc_active(svc) if sim.get("svc:" + svc, (None, 0))[1] <= time.time() else sim["svc:" + svc][0]
        _mon_update("svc-" + svc, not up, f"Alerta del sistema: {nom} no funciona ({svc}). Ho he de revisar.")
    t = _sim("temp", _temp_c())
    _mon_update("temp", t >= TEMP_MAX_C, f"Alerta del sistema: la Raspberry està massa calenta ({t:.0f} °C).")
    d = _sim("disk", _disk_pct())
    _mon_update("disk", d >= DISK_MAX_PCT, f"Alerta del sistema: queda poc espai d'emmagatzematge ({d:.0f} % ple).", need_bad=2)
    n = _sim("stt", _recent_errors("voice.log", STT_RX))
    _mon_update("stt", n >= ERR_MAX, "Alerta del sistema: el reconeixement de veu falla de manera repetida.", need_bad=1)
    n = _sim("tts", _recent_errors("audio.log", TTS_RX))
    _mon_update("tts", n >= ERR_MAX, "Alerta del sistema: la síntesi de veu falla de manera repetida.", need_bad=1)


def monitor_loop():
    time.sleep(MON_GRACE_S)
    log("Error watcher active (every", MON_INTERVAL_S, "s)")
    while True:
        try:
            monitor_once()
        except Exception as e:
            log("Error in the watcher:", e)
        time.sleep(MON_INTERVAL_S)


def _on_sim(m):
    d = m.data
    sim[str(d.get("key"))] = (d.get("value"), time.time() + float(d.get("secs", 300)))
    log("Test simulation:", d.get("key"), d.get("value"))


bus.on("iaia.monitor.sim", _on_sim)


def _on_mqtt_cut(m):
    """Only for controlled tests: breaks the bridge MQTT socket (like a network drop) and forces the paho automatic
        reconnection to take N seconds. Does not touch the broker."""
    secs = int(float(m.data.get("secs", 10)))

    def run():
        log("TEST: cutting MQTT", secs, "s")
        client.reconnect_delay_set(min_delay=secs, max_delay=secs)
        try:
            client._sock.close()
        except Exception as e:
            log("TEST: could not cut the socket:", e)
        time.sleep(secs + 5)
        client.reconnect_delay_set(min_delay=1, max_delay=int(CONF.get("reconnect_max_s", 30)))
    threading.Thread(target=run, daemon=True).start()


bus.on("iaia.monitor.mqtt_cut", _on_mqtt_cut)
if MON_ENABLED:
    threading.Thread(target=monitor_loop, daemon=True, name="monitor").start()


def mqtt_outage_started():
    if outage["since"] is None:
        outage["since"] = time.time()


def mqtt_outage_ended():
    """When MQTT is back: reports a long outage (short network ones are not worth an alert) and resends pending notices."""
    since, outage["since"] = outage["since"], None
    threading.Thread(target=flush_pending_alerts, daemon=True).start()
    if since and time.time() - since >= MQTT_MIN_S:
        mins = max(1, round((time.time() - since) / 60))
        # in a thread: on_connect runs in the paho network thread, and waiting for the PUBACK there would block it
        threading.Thread(target=notify_app, daemon=True, args=(
            "system", f"Alerta del sistema: la connexió amb el servidor s'ha perdut durant {mins} min i ja s'ha recuperat.",
            f"sys-mqtt-{int(since)}")).start()


def on_disconnect(c, userdata, *args):
    log("Disconnected from broker", args[-2] if len(args) >= 2 else "")
    mqtt_outage_started()   # so a network failure is no longer silent


def on_connect_fail(c, userdata, *args):
    log("Could not connect to the broker", CONF.get("host"), CONF.get("port"), "transport:", CONF.get("transport", "tcp"))
    mqtt_outage_started()


def on_connect(c, userdata, flags, rc, *extra):
    failed = getattr(rc, "is_failure", None)
    if (failed if failed is not None else rc != 0):
        log("Connection refused:", rc)
        return
    log("Connected to broker")
    c.subscribe(T_CMD, qos=1)
    publish_status()
    hist_publish()                                     # restore the retained history in case the broker lost it
    mqtt_outage_ended()                                # resend pending notices and report a long outage


# ---- Reminders from the app: the iaia-recordatoris skill applies the operation; here it is only forwarded and confirmed ----
rem_waiters = {}               # opid -> [Event, result]
REM_TIMEOUT_S = 8
REM_FIELDS = ("op", "rid", "reason", "when_local", "rep", "rev", "enabled", "scope", "snd", "prio", "from")
SND_IDS = ("defecte", "campana", "suau", "digital", "melodia", "alerta")


def _on_rem_result(m):
    w = rem_waiters.get(str(m.data.get("opid", "")))
    if w:
        w[1] = dict(m.data)
        w[0].set()


bus.on("iaia.reminders.op.result", _on_rem_result)


def do_rem(cmd):
    """Does not expire by age (operations may come from a queue stored while the Pi was off):
        they are idempotent because the skill remembers the opids already applied."""
    opid = str(cmd.get("id", ""))
    if not opid or cmd.get("op") not in ("add", "edit", "toggle", "cancel", "take"):
        return ack(opid, stage="rem", ok=False, error="invalid", msg="Operació no vàlida.")
    op = {k: cmd[k] for k in REM_FIELDS if k in cmd}
    op["opid"] = opid
    ev = threading.Event(); rem_waiters[opid] = [ev, None]
    try:
        bus.emit(Message("iaia.reminders.op", op))
        if not ev.wait(REM_TIMEOUT_S):
            log("Reminder: the skill did not answer", opid)
            return ack(opid, stage="rem", ok=False, error="no_disponible", msg="La Iaia no pot guardar-ho ara; es tornarà a provar.")
        res = rem_waiters[opid][1] or {}
        res.pop("opid", None)
        log("Reminder", cmd.get("op"), cmd.get("rid"), "->", "ok" if res.get("ok") else res.get("error"))
        ack(opid, stage="rem", **res)
        hist_publish()                                  # all family members now receive the updated list
    finally:
        rem_waiters.pop(opid, None)


# ---- IAIA general volume (app <-> Pi) ----
# app -> Pi:  cmd {type:"vol", id, op:"set"|"delta"|"reset"|"get", pct|delta, from, ts}
# Pi -> app:  ack {id, stage:"vol", ok, pct, rev}   ("ok" only once the Pi has applied AND stored it)  +  status.vol {pct, rev, t, by}
# The value lives in iaia_common.volum (a single place); the voice (iaia-volum skill) and the app change it through the same path.
vol_seen = collections.OrderedDict()
vol_last = [VOL.get()["rev"]]


def do_vol(cmd):
    mid = str(cmd.get("id", ""))
    if mid in vol_seen:                                            # resend (QoS 1): it is not applied twice
        return ack(mid, stage="vol", ok=True, **{k: v for k, v in VOL.get().items() if k in ("pct", "rev")}, dup=True)
    vol_seen[mid] = time.time()
    while len(vol_seen) > 200:
        vol_seen.popitem(last=False)
    if abs(time.time() - cmd.get("ts", time.time())) > 120:
        return ack(mid, stage="vol", ok=False, error="caducat", msg="L'ordre de volum era massa antiga.", **VOL.get())
    op, by = cmd.get("op", "set"), (_from(cmd) or "app")
    try:
        if op == "get":
            st = VOL.get()
        elif op == "reset":
            st = VOL.reset(by)
        elif op == "delta":
            d = int(cmd.get("delta", 0))
            st = VOL.change(max(-50, min(50, d)), by)
        elif op == "set":
            st = VOL.set_pct(int(cmd["pct"]), by)
        else:
            return ack(mid, stage="vol", ok=False, error="invalid", msg="Ordre de volum no vàlida.")
    except (KeyError, TypeError, ValueError):
        return ack(mid, stage="vol", ok=False, error="invalid", msg="Valor de volum no vàlid.")
    except Exception as e:
        log("Volume error", e)
        return ack(mid, stage="vol", ok=False, error="error", msg="No s'ha pogut desar el volum.")
    log("Volume:", op, "->", st["pct"], "%", by)
    ack(mid, stage="vol", ok=True, pct=st["pct"], rev=st["rev"])
    publish_status(light=True)


def _on_vol_changed(m):
    publish_status(light=True)                                               # change made by voice: all family members see it


bus.on("iaia.volum.changed", _on_vol_changed)


# ---- Voice messages (app <-> IAIA) ----
# app -> Pi:  cmd {type:"audio", id, i, n, size, sha, data(base64), from, mime, dur}  (chunks; the app queue is persistent)
#             cmd {type:"audio", op:"status", id}   -> ack {stage:"audio", ok, state|missing}
# Pi -> app:  ack {id, stage:"audio", ok, state:"received"}  when the audio is complete, validated and stored
# app <- Pi:  cmd {type:"audio_get", id:<request>, aid[, need:[i,...]]} -> ack {id:<request>, stage:"audio_data", aid, i, n, data, sha, size}
AUDIO_CONF = CONF.get("audio") if isinstance(CONF.get("audio"), dict) else {}
audio_waiters = {}               # aid -> {"acc": Event, "done": Event, "res": dict}
PLAY_ACCEPT_S = 6
PLAY_MAX_S = 240


def audio_ack(aid, **kw):
    client.publish(T_ACK, json.dumps({"id": aid, "stage": "audio", **kw}), qos=1)


def _audio_item(aid):
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == aid and i.get("kind") == "audio"), None)
        return dict(it) if it else None


def _on_audio_accepted(m):
    w = audio_waiters.get(str(m.data.get("id", "")))
    if w:
        w["acc"].set()


def _on_audio_played(m):
    w = audio_waiters.get(str(m.data.get("id", "")))
    if w:
        w["res"] = dict(m.data)
        w["done"].set()


bus.on("iaia.audio.accepted", _on_audio_accepted)
bus.on("iaia.audio.played", _on_audio_played)


def _play_audio(aid, name):
    """Asks the skill to announce and play the original audio (only once). Never blocks the bridge."""
    if not bus_ok():
        return log("Audio", aid, "stored; OVOS does not answer: not played")
    w = {"acc": threading.Event(), "done": threading.Event(), "res": {}}
    audio_waiters[aid] = w
    try:
        bus.emit(Message("iaia.audio.play", {"id": aid, "from": name, "path": AUD.path_of(aid)}))
        if not w["acc"].wait(PLAY_ACCEPT_S):
            bus.emit(Message("iaia.audio.cancel", {"id": aid}))        # no skill took it: it must not play later
            return log("Audio", aid, "not accepted by any skill; left unplayed")
        if w["done"].wait(PLAY_MAX_S):
            if w["res"].get("ok"):
                _audio_played(aid, int(time.time()))
            else:
                hist_update(aid, state="received", err=str(w["res"].get("error", ""))[:120] or None)
        else:
            bus.emit(Message("iaia.audio.cancel", {"id": aid}))
            log("Audio", aid, "playback did not finish in time")
    finally:
        audio_waiters.pop(aid, None)


def _audio_played(aid, ts):
    """Correct playback (technical state). Idempotent: only counts if later than the last one. Does NOT imply confirmation."""
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == aid and i.get("kind") == "audio"), None)
        if not it or ts <= int(it.get("tp", 0)):
            return False
        it["state"], it["tp"], it["np"] = "played", int(ts), int(it.get("np", 0)) + 1
        it.pop("err", None)
        _hist_save_locked()
    hist_publish()
    return True


def _audio_confirmed(aid, ts):
    """The elderly person said they listened to it. Deletes nothing: the audio stays available. Idempotent."""
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == aid and i.get("kind") == "audio" and i.get("dir") != "out"), None)
        if not it or it.get("conf") == "confirmed":
            return False
        it["conf"], it["tc"] = "confirmed", int(ts)
        _hist_save_locked()
    hist_publish()
    return True


def apply_audio_events():
    """Applies the on-disk queue of states made by the skills (mailbox, spoken confirmations). Retryable and idempotent."""
    n = 0
    for e in EVT.drain():
        try:
            aid, ts = str(e.get("id", "")), int(e.get("ts", time.time()))
            if e.get("ev") == "played":
                n += _audio_played(aid, ts)
            elif e.get("ev") == "confirm":
                n += _audio_confirmed(aid, ts)
        except Exception as ex:
            log("Unreadable audio event:", ex)
    return n


bus.on("iaia.audio.spool", lambda m: threading.Thread(target=apply_audio_events, daemon=True).start())


def do_audio(cmd):
    aid = str(cmd.get("id", ""))
    if not AUD.enabled(AUDIO_CONF):
        return audio_ack(aid, ok=False, error="desactivat", msg="Els missatges de veu estan desactivats a la Iaia.")
    if cmd.get("op") == "status":                     # the app asks what is missing from an upload
        it = _audio_item(aid)
        if it and AUD.exists(aid):
            return audio_ack(aid, ok=True, state=it.get("state", "received"), dur=it.get("dur"))
        miss = AUD.missing_of(aid)
        return audio_ack(aid, ok=False, error="incomplet" if miss is not None else "desconegut", missing=miss)
    res = AUD.put_chunk(cmd)
    st = res["state"]
    if st == "partial":
        return
    if st == "error":
        log("Audio rejected", aid, res.get("code"))
        return audio_ack(aid, ok=False, error=res.get("code", "error"), msg=res.get("msg", "No s'ha pogut rebre l'àudio."))
    if st == "exists":                                # resend after a reconnection: it is not duplicated nor played again
        it = _audio_item(aid)
        return audio_ack(aid, ok=True, state=(it or {}).get("state", "received"), dur=(it or {}).get("dur"), dup=True)
    name = _from(cmd)
    hist_add({"id": aid, "kind": "audio", "dir": "in", "text": "Missatge de veu", "from": name, "dur": res["dur"],
              "size": res["size"], "mime": res["mime"], "state": "received", "conf": "pending", "t": int(time.time())})
    audio_ack(aid, ok=True, state="received", dur=res["dur"])
    log("Audio received", aid, f"{res['dur']}s", name)
    _play_audio(aid, name)


def do_audio_get(cmd):
    rid = str(cmd.get("id", ""))
    aid = str(cmd.get("aid", ""))
    def fail(code, msg):
        client.publish(T_ACK, json.dumps({"id": rid, "stage": "audio_data", "aid": aid, "ok": False, "error": code, "msg": msg}), qos=1)
    if not AUD.enabled(AUDIO_CONF):
        return fail("desactivat", "Els missatges de veu estan desactivats a la Iaia.")
    if not _audio_item(aid):                         # only audios from this IAIA's history are served
        return fail("no_existeix", "Aquest àudio ja no està disponible.")
    chunks = AUD.read_chunks(aid)
    if chunks is None:
        return fail("no_existeix", "Aquest àudio ja no està disponible.")
    need = cmd.get("need")
    need = {int(x) for x in need if isinstance(x, int)} if isinstance(need, list) else None
    for c in chunks:
        if need is None or c["i"] in need:
            client.publish(T_ACK, json.dumps({"id": rid, "stage": "audio_data", "aid": aid, "ok": True, **c}), qos=1)


def _on_audio_out(m):
    """The skill recorded a voice message from the elderly person: it is converted, stored and added to the history."""
    aid, src = str(m.data.get("id", "")), str(m.data.get("path", ""))
    def run():
        if not AUD.enabled(AUDIO_CONF):
            return bus.emit(Message("iaia.audio.out.result", {"id": aid, "ok": False, "error": "desactivat"}))
        ok, dur, err = AUD.ingest_file(aid, src)
        if ok:
            hist_add({"id": aid, "kind": "audio", "dir": "out", "text": "Missatge de veu", "from": "", "dur": round(dur, 1),
                      "size": os.path.getsize(AUD.path_of(aid)), "mime": "audio/mp4", "state": "sent", "t": int(time.time())})
        bus.emit(Message("iaia.audio.out.result", {"id": aid, "ok": ok, "error": err, "dur": round(dur, 1)}))
    threading.Thread(target=run, daemon=True).start()


bus.on("iaia.audio.out", _on_audio_out)
AUD.ensure_dirs()
apply_audio_events()
with hist_lock:
    _n = AUD.sweep_orphans([i["id"] for i in hist_items if i.get("kind") == "audio"])
if _n:
    log("Orphan audios deleted:", _n)


def handle_cmd(payload: bytes):
    try:
        cmd = json.loads(payload)
        mid = cmd["id"]
    except Exception:
        return log("Unreadable command, ignored")
    if cmd.get("type") == "push":                                  # Web Push subscriptions: handled by the iaia-push service, not the bridge
        return
    if cmd.get("type") == "rem":                                   # reminder operations from the app (the phone's persistent queue)
        return do_rem(cmd)
    if cmd.get("type") == "vol":                                   # IAIA general volume from the app
        return do_vol(cmd)
    if cmd.get("type") == "audio":                                 # voice message from the app (chunks; does not expire: it comes from a persistent queue)
        return do_audio(cmd)
    if cmd.get("type") == "audio_get":                             # the app requests an audio from the history
        return do_audio_get(cmd)
    if cmd.get("type") == "msg_ack":                               # the app confirms it received a voluntary message
        ev = app_waiters.get(str(mid))
        if ev:
            ev.set()
        return
    if cmd.get("type") == "ping":                                  # ping/pong: answers instantly and does not speak
        if abs(time.time() - cmd.get("ts", time.time())) > 120:
            return ack(mid, stage="pong", ok=False, error="Ping caducado")
        log("Ping received")
        return ack(mid, stage="pong", ok=True, bus=bus_ok(), ver=VERSION, ts=int(time.time()))
    if cmd.get("type") == "ask" and str(cmd.get("text", "")).strip():
        if abs(time.time() - cmd.get("ts", time.time())) > 120:
            return ack(mid, stage="reply", ok=False, error="Mensaje caducado")
        hist_add({"id": mid, "kind": "call", "text": str(cmd["text"])[:MAX_CHARS], "from": _from(cmd), "state": "received"})
        ack(mid, stage="received")
        try:
            ask(mid, str(cmd["text"]))
            log("Call finished:", str(cmd["text"])[:60])
        except Exception as e:
            log("Call error:", e)
            ack(mid, stage="reply", ok=False, error=str(e))
        return
    if cmd.get("type") != "say" or not str(cmd.get("text", "")).strip():
        return ack(mid, ok=False, error="Comando no válido")
    if abs(time.time() - cmd.get("ts", time.time())) > 120:      # avoids repeats of old messages
        return ack(mid, ok=False, error="Mensaje caducado")
    hist_add({"id": mid, "kind": "say", "text": str(cmd["text"])[:MAX_CHARS], "from": _from(cmd), "state": "received"})
    ack(mid, stage="received")
    try:
        say(str(cmd["text"]))
        ack(mid, stage="said", ok=True)
        log("Said:", str(cmd["text"])[:60])
    except Exception as e:
        log("Error while speaking:", e)
        ack(mid, stage="said", ok=False, error=str(e))


def on_message(c, userdata, msg):
    threading.Thread(target=handle_cmd, args=(msg.payload,), daemon=True).start()


client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_connect_fail = on_connect_fail
client.on_message = on_message


def stop(*_):
    try:
        hist_publish()                                 # leaves the latest data in the retained history before shutting down
    except Exception:
        pass
    try:
        client.publish(T_STATUS, json.dumps({"online": False, "ts": int(time.time())}), qos=1, retain=True).wait_for_publish(3)
    finally:
        client.disconnect()
        sys.exit(0)


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)

client.connect_async(CONF["host"], int(CONF.get("port", 8883)), keepalive=int(CONF.get("keepalive", 30)))
client.loop_start()
hb_n = 0
while True:
    time.sleep(HEARTBEAT_S)
    publish_status()
    with hist_lock:
        changed = _hist_prune_locked()
        if changed:
            _hist_save_locked()
    try:
        m = os.path.getmtime(REM_PATH)
    except OSError:
        m = 0
    hb_n += 1
    if m != rem_mtime:                                 # the reminders store changed (in case the bus event was lost)
        rem_mtime = m
        changed = True
        scan_unconfirmed()
    apply_audio_events()                               # states made by the skills that did not arrive through the bus
    _v = VOL.get()["rev"]
    if _v != vol_last[0]:                               # volume change that did not arrive through the bus
        vol_last[0] = _v
        publish_status(light=True)
    if hb_n % 120 == 0:                                # every hour: audio files without a message
        with hist_lock:
            AUD.sweep_orphans([i["id"] for i in hist_items if i.get("kind") == "audio"])
    if changed or hb_n % 10 == 0:                      # and every 5 min, so the retained history carries recent technical data
        hist_publish()
