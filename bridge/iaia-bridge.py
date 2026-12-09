#!/usr/bin/env python3
"""iaia-bridge: puente MQTT <-> bus de mensajes de OVOS (Raspberry Pi de Iaia).

Qué hace
  * Publica el estado del dispositivo (retenido) en  <prefix>/<device_id>/status
      {"online": true, "ts": 1731930000, "ver": "0.1"}   cada 30 s (latido).
    Si el puente muere o se pierde la red, el broker publica {"online": false}
    (Last Will), así la app ve «Inactivo» en verde->gris.
  * Escucha  <prefix>/<device_id>/cmd  con {"id","type":"say","text"} y hace que
    Iaia lo diga en voz alta emitiendo un mensaje `speak` en el bus de OVOS.
  * Llamada: {"type":"ask","text":...} -> Iaia dice el texto, escucha UNA respuesta y la devuelve
    (ack stages: received, said, listening, reply{text}). Necesita la skill ovos-skill-iaia-familia.
  * Ping: {"type":"ping"} -> responde {"stage":"pong","ok":true,"bus":...,"ver":...} sin hablar.
  * Responde en  <prefix>/<device_id>/ack: primero {"stage":"received"} y, cuando
    termina de hablar, {"stage":"said","ok":true}.

Seguridad
  * NO expone el bus de OVOS a Internet: el puente solo hace conexión SALIENTE al broker.
  * Las credenciales viven en ~/.config/iaia-bridge.json (chmod 600), nunca en el repo.
    Plantilla:
      {"host": "<HOST_DEL_BROKER>", "port": 8883, "tls": true,
       "username": "<USUARIO>", "password": "<PASSWORD>",
       "device_id": "IAIA-XXXX-XXXX", "prefix": "iaia"}
"""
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
from iaia_common import volum as VOL     # missatges de veu (emmagatzematge i trossos); interruptor: ~/.local/share/iaia-audio/audio_off
from ovos_bus_client import Message, MessageBusClient

VERSION = "0.4"
CONF_PATH = os.path.expanduser(os.environ.get("IAIA_BRIDGE_CONF", "~/.config/iaia-bridge.json"))
HEARTBEAT_S = 30
MAX_CHARS = 300
SPEAK_TIMEOUT_S = 45
ACCEPT_TIMEOUT_S = 4      # la skill iaia-familia debe responder en este tiempo
START_TIMEOUT_S = 8       # tras la frase disparadora, la skill debe empezar en este tiempo
TRIGGER_UTTERANCE = "inicia la trucada de la família"   # debe coincidir con locale/ca-ES/intents/trucada.intent de la skill
REPLY_TIMEOUT_S = 60      # tiempo máximo esperando la respuesta de la persona

with open(CONF_PATH) as f:
    CONF = json.load(f)
DEVICE_ID = CONF["device_id"]
PREFIX = CONF.get("prefix", "iaia")
T_STATUS = f"{PREFIX}/{DEVICE_ID}/status"
T_CMD = f"{PREFIX}/{DEVICE_ID}/cmd"
T_ACK = f"{PREFIX}/{DEVICE_ID}/ack"
T_HISTORY = f"{PREFIX}/{DEVICE_ID}/history"        # Pi -> app, retenido (historial común)
T_MESSAGES = f"{PREFIX}/{DEVICE_ID}/messages"     # Pi -> app: mensajes voluntarios (issue #7)
APP_ACK_WAIT_S = 5        # tiempo esperando que la app confirme la recepción de un mensaje voluntario
DUP_WINDOW_S = 30         # un mismo texto no se reenvía dentro de esta ventana
MSG_MAX_CHARS = 500
# Historial compartido (issue #7). La Pi es la única que escribe; se guarda en un fichero local (600) y,
# solo si "history_publish" es true en la config, se publica retenido en iaia/<id>/history.
HISTORY_MAX = 30                          # últimos 30 mensajes
HISTORY_TTL_S = 7 * 24 * 3600             # caducidad: 7 días


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---- Texto -> frase apta para Piper (mismas reglas aprendidas en el proyecto) ----
def prepare_for_tts(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]
    text = re.sub(r"(\d+)\.(\d+)", r"\1 coma \2", text)   # 20.8 -> "20 coma 8" (el punto se lee como millar)
    if text and text[-1] not in ".!?":
        text += "."                                       # sin punto final Piper puede acabar con un "rrrr"
    return text


# ---- Bus de OVOS ----
bus = MessageBusClient()
bus.run_in_thread()
audio_done = threading.Event()
bus.on("recognizer_loop:audio_output_end", lambda m: audio_done.set())
speak_lock = threading.Lock()   # una frase cada vez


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


# ---- llamada: decir, escuchar y devolver la respuesta (necesita la skill ovos-skill-iaia-familia) ----
asks = {}                      # id -> Queue de eventos de la skill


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
    """Dice el mensaje, escucha una respuesta y la publica. Mantiene el bloqueo de voz durante toda la llamada."""
    with speak_lock:
        q = queue.Queue(); asks[mid] = q
        try:
            bus.emit(Message("iaia.familia.ask", {"id": mid, "text": prepare_for_tts(text)}))
            try:
                name, d = _wait_event(q, "accepted", ACCEPT_TIMEOUT_S)
                if name == "reply":
                    return ack(mid, stage="reply", ok=False, error=d.get("error", "Error en la skill"))
            except queue.Empty:
                log("La skill iaia-familia no respondió: digo el mensaje sin escuchar")
                _speak(text)
                ack(mid, stage="said", ok=True)
                return ack(mid, stage="reply", ok=False, error="Iaia ha dicho el mensaje, pero no puede escuchar: falta instalar la skill iaia-familia.")
            # La skill solo puede capturar la respuesta si ovos-core le despacha una intención:
            # enviamos la frase disparadora como si fuera una orden de voz.
            bus.emit(Message("recognizer_loop:utterance", {"utterances": [TRIGGER_UTTERANCE], "lang": "ca-ES"},
                             {"source": "audio", "destination": "skills", "client_name": "iaia-bridge"}))
            try:
                _wait_event(q, "started", START_TIMEOUT_S)
            except queue.Empty:
                bus.emit(Message("iaia.familia.cancel", {"id": mid}))
                log("La skill no recibió la intención disparadora: digo el mensaje sin escuchar")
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
    transport = CONF.get("transport", "tcp")           # "tcp" (8883/1883) o "websockets" (p. ej. 443 tras un proxy)
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid, transport=transport)   # paho-mqtt >= 2
    except AttributeError:
        return mqtt.Client(client_id=cid, transport=transport)                                      # paho-mqtt 1.x


client = make_client()
if CONF.get("username"):
    client.username_pw_set(CONF["username"], CONF.get("password"))
if CONF.get("tls", True):
    client.tls_set()   # valida el certificado del broker con las CA del sistema
if CONF.get("transport") == "websockets":
    client.ws_set_options(path=CONF.get("ws_path", "/mqtt"))
client.reconnect_delay_set(min_delay=1, max_delay=int(CONF.get("reconnect_max_s", 120)))
client.will_set(T_STATUS, json.dumps({"online": False, "ts": int(time.time())}), qos=1, retain=True)


# ---- Telemetría de la Pi (apartado «Estat del sistema» de la app) ----
# Va dentro del latido (status, retenido, cada 30 s) y no pasa nunca por el historial de mensajes.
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
        if not (light and last_sys):                   # light: solo cambió el volumen; no se recalculan los servicios
            last_sys = sys_snapshot()
    except Exception as e:
        log("Telemetría: error", e)
    payload = {"online": bus_ok(), "ts": int(time.time()), "ver": VERSION}
    payload["vol"] = VOL.get()                         # volum general d'IAIA (valor real aplicat i desat a la Pi)
    if last_sys:
        payload["sys"] = last_sys
    client.publish(T_STATUS, json.dumps(payload), qos=1, retain=True)


# ---- Recordatorios reales de la Pi (apartado «Recordatoris» de la app, solo consulta) ----
REM_PATH = os.path.expanduser("~/.local/share/iaia-recordatoris/recordatoris.json")
REM_KEEP_DONE = 20
rem_mtime = 0


def reminders_snapshot():
    """Lista tal como está en el almacén de la skill (no se deduce del historial). Pendientes y últimos realizados."""
    try:
        with open(REM_PATH, encoding="utf-8") as f:
            d = json.load(f)
        items = d["items"] if isinstance(d, dict) else d
        upd = int(os.path.getmtime(REM_PATH))
    except FileNotFoundError:
        return {"upd": int(time.time()), "items": []}
    except Exception as e:
        log("Recordatorios ilegibles:", e)
        return None
    try:
        from ovos_skill_iaia_recordatoris import parser as P
        speak2 = P.reason_second_person
    except Exception:
        speak2 = lambda t: t
    out = []
    for i in items:
        try:
            if i.get("state") == "cancelled" or str(i.get("id", "")).startswith("e2e-"):   # cancelados y pruebas internas no se publican
                continue
            raw = i.get("reason") or ""
            reason = (raw if i.get("src") == "app" else speak2(raw) or "").strip()      # los de voz se muestran en 2.ª persona
            out.append({"id": i["id"], "when": i["when"], "reason": reason[:200], "state": i["state"], "fired": i.get("fired_at", ""),
                        "rep": i.get("rep") or {"freq": "once"}, "enabled": i.get("enabled", True), "rev": i.get("rev", 1),
                        "src": i.get("src", "voice"), "snd": i.get("snd") if i.get("snd") in SND_IDS else "defecte", "prio": i.get("prio") if i.get("prio") in ("normal", "important", "molt", "no") else "normal",
                        "attempts": i.get("attempts", 0), "confirmed": i.get("confirmed_at", ""), "alert": bool(i.get("alert_sent")), "series": i.get("series", ""), "start": i.get("start", i["when"])})
        except Exception:
            continue
    pend = sorted([i for i in out if i["state"] == "pending"], key=lambda i: i["when"])
    done = sorted([i for i in out if i["state"] != "pending"], key=lambda i: i["when"], reverse=True)[:REM_KEEP_DONE]
    return {"upd": upd, "items": pend + done}


def ack(mid, **kw):
    client.publish(T_ACK, json.dumps({"id": mid, **kw}), qos=1)
    hist_on_ack(mid, kw)


# ---- Historial compartido (issue #7) ----
HISTORY_PATH = os.path.expanduser(CONF.get("history_path", "~/.local/state/iaia-bridge/history.json"))
HISTORY_PUBLISH = bool(CONF.get("history_publish", False))   # False = solo se guarda en la Pi, NO se publica en el broker
hist_lock = threading.Lock()
hist_items = []           # más nuevo primero: {id, kind: call|say|voluntary, text, t, from, state, reply, source, err}


SEP_TTL_S = 30 * 24 * 3600           # historiales propios: alertas técnicas y avisos de recordatorios (no restan sitio a los 30 mensajes)
SEP_MAX = 30                         # máximo por apartado
SYS_ALERT_TTL_S, SYS_ALERT_MAX = SEP_TTL_S, SEP_MAX


def _bucket(i):
    """Cada apartado de la app tiene su propio historial: «system» (Estat del sistema), «reminder» (Recordatoris > Realitzats)
    y el resto (Missatges recents: conversaciones, voluntarios y avisos de temporizador)."""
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
    # un àudio sense fitxer ja no es pot reproduir: no es manté ni es publica (es deixa un marge per als que s'estan desant)
    keep = [i for i in keep if not (i.get("kind") == "audio" and now - i.get("t", now) > 120 and not AUD.exists(i["id"]))]
    kept_ids = {i["id"] for i in keep}
    for i in hist_items:                                  # el fitxer d'un àudio caducat s'esborra amb el seu missatge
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
        log("Historial cargado:", len(hist_items), "mensajes")
    except FileNotFoundError:
        pass
    except Exception as e:
        log("Historial ilegible, empiezo vacío:", e)


def _hist_save_locked():
    os.makedirs(os.path.dirname(HISTORY_PATH), exist_ok=True)
    tmp = HISTORY_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"v": 1, "items": hist_items}, f, ensure_ascii=False)
    os.replace(tmp, HISTORY_PATH)


def scan_unconfirmed():
    """Recordatorios «Sense confirmació» del almacén: garantiza UNA alerta por aparición aunque el evento del bus se perdiera
    (puente parado, reinicio). Deduplica por id (`rcu-<id>`) con el fichero de avisos vistos."""
    try:
        with open(REM_PATH, encoding="utf-8") as f:
            d = json.load(f)
        items = d["items"] if isinstance(d, dict) else d
        from ovos_skill_iaia_recordatoris import ops as O, parser as P
        if not hasattr(O, "alert_texts"):
            return                                   # versión de la skill sin confirmación por voz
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
    """Publica el historial retenido (QoS 1). Solo si history_publish está activado en la config."""
    if not HISTORY_PUBLISH or not client.is_connected():
        return
    with hist_lock:
        _hist_prune_locked()
        body = {"v": 1, "ts": int(time.time()), "items": [i for i in hist_items if not str(i.get("id", "")).startswith("e2e-")]}   # e2e-*: proves, no es publiquen
    if last_sys:
        body["sys"] = last_sys                        # últimos datos técnicos: sobreviven al «offline» del latido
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
    """Convierte los ack finales de las órdenes de la app en estado del historial."""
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


# ---- Mensajes voluntarios de la persona mayor hacia la app (issue #7) ----
# Estados reales del envío (nunca se da por recibido solo porque el broker lo aceptó):
#   published = el broker confirmó la publicación (PUBACK)    delivered = además la app confirmó la recepción
app_waiters = {}          # id del mensaje -> Event, lo activa el ack de la app (cmd {"type":"msg_ack","id":...})
recent_sent = {}          # texto normalizado -> hora del último envío (anti-duplicados)
send_lock = threading.Lock()


def send_to_app(texto, source="iaia_voluntary", mid=None, tipo="message", category=None, extra=None):
    """Publica el mensaje en iaia/<id>/messages. Devuelve (publicado_en_broker, id, error)."""
    mid = mid or f"m{int(time.time() * 1000):x}"
    if not client.is_connected():
        log("ERROR send_to_app: sin conexión MQTT")
        return False, mid, "Sin conexión con el broker"
    payload = {"id": mid, "type": tipo, "source": source, "text": str(texto), "ts": int(time.time())}
    if category:
        payload["category"] = category                 # timer | reminder | system (avisos, issue #9)
    if extra:
        payload.update({k: v for k, v in extra.items() if k in ("title", "sub", "at")})   # alerta de recordatorio sin confirmar
    try:
        res = client.publish(T_MESSAGES, json.dumps(payload, ensure_ascii=False), qos=1, retain=False)
        if res.rc != mqtt.MQTT_ERR_SUCCESS:
            log("ERROR send_to_app: rc", res.rc)
            return False, mid, f"Error MQTT {res.rc}"
        res.wait_for_publish(timeout=5)
        if not res.is_published():
            log("ERROR send_to_app: el broker no confirmó la publicación")
            return False, mid, "El broker no confirmó la publicación"
        log("send_to_app: publicado y confirmado por el broker", mid, source)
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
            log("Mensaje duplicado ignorado")
            return done(ok=False, stage="rejected", error="duplicat")
        recent_sent[key] = now
        ev = threading.Event(); app_waiters[sid] = ev
    try:
        published, mid, err = send_to_app(text, source=source, mid=sid or None)
        if not published:
            with send_lock:
                recent_sent.pop(key, None)      # el intento falló: permite reintentar
            return done(ok=False, stage="failed", error=err)
        if ev.wait(APP_ACK_WAIT_S):
            log("La app confirmó la recepción", mid)
            hist_add({"id": mid, "kind": "voluntary", "source": source, "text": text, "from": "", "state": "delivered"})
            return done(ok=True, stage="delivered")
        log("Publicado, pero la app no ha confirmado la recepción en", APP_ACK_WAIT_S, "s")
        hist_add({"id": mid, "kind": "voluntary", "source": source, "text": text, "from": "", "state": "published"})
        return done(ok=True, stage="published")
    finally:
        app_waiters.pop(sid, None)


def on_app_send(message):
    threading.Thread(target=_do_app_send, args=(dict(message.data),), daemon=True).start()


bus.on("iaia.app.send", on_app_send)


# ---- Avisos y alertas hacia la app (issue #9) ----
# Categorías: timer (temporizador acabado), reminder (recordatorio), system (alerta del sistema).
# Todo aviso se guarda SIEMPRE primero en el historial local (kind "alert"): si MQTT está caído se queda "pending" y se
# publica al volver la conexión (el historial retenido se republica en on_connect y los pendientes se reenvían en vivo).
# El envío en vivo (topic messages + msg_ack de la app) es un extra para el aviso inmediato; nunca bloquea la voz local.
STATE_DIR = os.path.expanduser("~/.local/state/iaia-bridge")
SEEN_PATH = os.path.join(STATE_DIR, "avisos-vistos.json")
MON_PATH = os.path.join(STATE_DIR, "monitor-estado.json")
CATEGORIES = ("timer", "reminder", "system")
notif_lock = threading.Lock()
notif_seen = {}               # id -> hora; anti-duplicados también tras reiniciar el puente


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
    """Guarda el aviso en el historial compartido y lo envía a la app si hay conexión. Devuelve el estado final."""
    text = " ".join(str(text).split())[:MSG_MAX_CHARS]
    nid = str(nid)
    if category not in CATEGORIES or not text:
        log("Aviso rechazado (categoría o texto no válidos):", category)
        return "rejected"
    with notif_lock:
        now = time.time()
        for k in [k for k, t in notif_seen.items() if now - t > HISTORY_TTL_S]:
            notif_seen.pop(k, None)
        if nid in notif_seen:
            log("Aviso duplicado ignorado:", nid)
            return "duplicate"
        notif_seen[nid] = now
        _save_json(SEEN_PATH, notif_seen)
    item = {"id": nid, "kind": "alert", "category": category, "source": "iaia_alert", "text": text, "from": "", "state": "pending"}
    if extra:
        item.update({k: v for k, v in extra.items() if k in ("title", "sub", "at") and v})
    hist_add(item)                                     # persistente; se republica solo al volver MQTT
    return _push_alert(item)


def _push_alert(item):
    nid = item["id"]
    if not client.is_connected():
        log("Aviso guardado, pendiente de enviar (sin MQTT):", nid)
        return "pending"
    ev = threading.Event()
    app_waiters[nid] = ev
    try:
        published, _, err = send_to_app(item["text"], source="iaia_alert", mid=nid, tipo="alert", category=item["category"],
                                              extra={k: item.get(k) for k in ("title", "sub", "at")})
        if not published:
            log("Aviso pendiente:", nid, err)
            return "pending"
        state = "delivered" if ev.wait(APP_ACK_WAIT_S) else "published"
        hist_update(nid, state=state)
        log("Aviso", item["category"], state, nid)
        return state
    finally:
        app_waiters.pop(nid, None)


def flush_pending_alerts():
    """Tras recuperar MQTT: reenvía en vivo los avisos que quedaron pendientes (la app los deduplica por id)."""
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

# -- temporizadores: el puente ve cuándo se crea (duración dicha) y cuándo caduca (diálogo expired_timer de ovos-skill-alerts).
#    Si el temporizador se cancela, la skill no dice nada al caducar, así que no hay aviso.
timers_made = []              # [(hora prevista de caducidad, texto de la duración)]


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
            timers_made.remove(t)                      # temporizador cancelado o ya pasado
        elif abs(t[0] - now) <= 15 and (best is None or abs(t[0] - now) < abs(best[0] - now)):
            best = t
    if best:
        timers_made.remove(best)
        text = f"El temporitzador de {best[1]} ha finalitzat."
    else:
        text = "El temporitzador ha finalitzat."
    nid = f"tm{int(now // 90)}{abs(hash(text)) % 100000}"      # la skill repite el diálogo cada 20 s: misma ventana de 90 s = mismo aviso
    threading.Thread(target=notify_app, args=("timer", text, nid), daemon=True).start()


bus.on("ovos-skill-alerts.openvoiceos:create_timer", _on_timer_created)
bus.on("speak", _on_speak_dialog)
bus.on("ovos.utterance.speak", _on_speak_dialog)

# -- vigilante ligero de errores importantes (un solo hilo, sin servicios nuevos) --
MON = CONF.get("monitor", {}) if isinstance(CONF.get("monitor"), dict) else {}
MON_ENABLED = bool(MON.get("enabled", True))
MON_INTERVAL_S = float(MON.get("interval_s", 60))
MON_GRACE_S = float(MON.get("grace_s", 180))          # tras arrancar el puente no se vigila nada (el arranque de OVOS es lento)
MQTT_MIN_S = float(MON.get("mqtt_min_s", 120))      # caídas de MQTT más cortas que esto no se avisan
MON_REPEAT_S = float(MON.get("repeat_s", 12 * 3600))  # si la misma incidencia sigue activa, un único recordatorio cada 12 h
SERVICES = {"ovos-messagebus": "el bus de missatges", "ovos-skills": "les habilitats d'IAIA", "ovos-listener": "el reconeixement de veu",
            "ovos-audio": "la síntesi de veu", "ovos-phal": "el maquinari (PHAL)"}
TEMP_MAX_C, DISK_MAX_PCT = 80.0, 90.0
ERR_WINDOW_S, ERR_MAX = 600, 5                          # 5 errores reales de STT/TTS en 10 min = fallo persistente
LOG_DIR = os.path.expanduser("~/.local/state/mycroft")
STT_RX = re.compile(r"- ERROR - .*(Failed to open microphone|stt|transcri)", re.I)
TTS_RX = re.compile(r"- ERROR - .*(tts|piper|aplay|pw-play|playback)", re.I)
sim = {}                      # simulación controlada de pruebas: clave -> (valor, caduca)   (evento iaia.monitor.sim)
mon_state = _load_json(MON_PATH, {})   # clave -> {"active": bool, "sent": ts}
mon_bad = {}                  # clave -> comprobaciones malas seguidas
mon_ok = {}                   # clave -> comprobaciones buenas seguidas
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
        return True            # si no se puede comprobar, no se alerta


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
    """Errores reales de las últimas líneas del log en los últimos ERR_WINDOW_S segundos."""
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
    """Dispara UNA alerta cuando la condición se mantiene need_bad revisiones seguidas; se rearma tras need_ok revisiones buenas."""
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
    log("Vigilante de errores activo (cada", MON_INTERVAL_S, "s)")
    while True:
        try:
            monitor_once()
        except Exception as e:
            log("Error en el vigilante:", e)
        time.sleep(MON_INTERVAL_S)


def _on_sim(m):
    d = m.data
    sim[str(d.get("key"))] = (d.get("value"), time.time() + float(d.get("secs", 300)))
    log("Simulación de prueba:", d.get("key"), d.get("value"))


bus.on("iaia.monitor.sim", _on_sim)


def _on_mqtt_cut(m):
    """Solo para pruebas controladas: rompe el socket MQTT del puente (como una caída de red) y fuerza que la reconexión
    automática de paho tarde N segundos. No toca el broker."""
    secs = int(float(m.data.get("secs", 10)))

    def run():
        log("PRUEBA: corto MQTT", secs, "s")
        client.reconnect_delay_set(min_delay=secs, max_delay=secs)
        try:
            client._sock.close()
        except Exception as e:
            log("PRUEBA: no pude cortar el socket:", e)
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
    """Al volver MQTT: avisa de una caída larga (las cortas, de red, no merecen alerta) y reenvía los avisos pendientes."""
    since, outage["since"] = outage["since"], None
    threading.Thread(target=flush_pending_alerts, daemon=True).start()
    if since and time.time() - since >= MQTT_MIN_S:
        mins = max(1, round((time.time() - since) / 60))
        # en un hilo: on_connect corre en el hilo de red de paho, y esperar el PUBACK desde ahí lo bloquearía
        threading.Thread(target=notify_app, daemon=True, args=(
            "system", f"Alerta del sistema: la connexió amb el servidor s'ha perdut durant {mins} min i ja s'ha recuperat.",
            f"sys-mqtt-{int(since)}")).start()


def on_disconnect(c, userdata, *args):
    log("Desconectado del broker", args[-2] if len(args) >= 2 else "")
    mqtt_outage_started()   # así un fallo de red ya no es silencioso


def on_connect_fail(c, userdata, *args):
    log("No se pudo conectar con el broker", CONF.get("host"), CONF.get("port"), "transporte:", CONF.get("transport", "tcp"))
    mqtt_outage_started()


def on_connect(c, userdata, flags, rc, *extra):
    failed = getattr(rc, "is_failure", None)
    if (failed if failed is not None else rc != 0):
        log("Conexión rechazada:", rc)
        return
    log("Conectado al broker")
    c.subscribe(T_CMD, qos=1)
    publish_status()
    hist_publish()                                     # restituye el historial retenido si el broker lo hubiera perdido
    mqtt_outage_ended()                                # reenvía avisos pendientes y avisa de una caída larga


# ---- Recordatorios desde la app: la skill iaia-recordatoris aplica la operación; aquí solo se reenvía y se confirma ----
rem_waiters = {}               # opid -> [Event, resultado]
REM_TIMEOUT_S = 8
REM_FIELDS = ("op", "rid", "reason", "when_local", "rep", "rev", "enabled", "scope", "snd", "prio")
SND_IDS = ("defecte", "campana", "suau", "digital", "melodia", "alerta")


def _on_rem_result(m):
    w = rem_waiters.get(str(m.data.get("opid", "")))
    if w:
        w[1] = dict(m.data)
        w[0].set()


bus.on("iaia.reminders.op.result", _on_rem_result)


def do_rem(cmd):
    """No caduca por antigüedad (las operaciones pueden venir de una cola guardada mientras la Pi estaba apagada):
    son idempotentes porque la skill recuerda los opid ya aplicados."""
    opid = str(cmd.get("id", ""))
    if not opid or cmd.get("op") not in ("add", "edit", "toggle", "cancel"):
        return ack(opid, stage="rem", ok=False, error="invalid", msg="Operació no vàlida.")
    op = {k: cmd[k] for k in REM_FIELDS if k in cmd}
    op["opid"] = opid
    ev = threading.Event(); rem_waiters[opid] = [ev, None]
    try:
        bus.emit(Message("iaia.reminders.op", op))
        if not ev.wait(REM_TIMEOUT_S):
            log("Recordatorio: la skill no respondió", opid)
            return ack(opid, stage="rem", ok=False, error="no_disponible", msg="La Iaia no pot guardar-ho ara; es tornarà a provar.")
        res = rem_waiters[opid][1] or {}
        res.pop("opid", None)
        log("Recordatorio", cmd.get("op"), cmd.get("rid"), "->", "ok" if res.get("ok") else res.get("error"))
        ack(opid, stage="rem", **res)
        hist_publish()                                  # todos los familiares reciben ya la lista actualizada
    finally:
        rem_waiters.pop(opid, None)


# ---- Volum general d'IAIA (app <-> Pi) ----
# app -> Pi:  cmd {type:"vol", id, op:"set"|"delta"|"reset"|"get", pct|delta, from, ts}
# Pi -> app:  ack {id, stage:"vol", ok, pct, rev}   (només «ok» quan la Pi ja l'ha aplicat I desat)  +  status.vol {pct, rev, t, by}
# El valor viu a iaia_common.volum (un sol lloc); la veu (skill iaia-volum) i l'app el canvien pel mateix camí.
vol_seen = collections.OrderedDict()
vol_last = [VOL.get()["rev"]]


def do_vol(cmd):
    mid = str(cmd.get("id", ""))
    if mid in vol_seen:                                            # reenviament (QoS 1): no s'aplica dues vegades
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
        log("Volum: error", e)
        return ack(mid, stage="vol", ok=False, error="error", msg="No s'ha pogut desar el volum.")
    log("Volum:", op, "->", st["pct"], "%", by)
    ack(mid, stage="vol", ok=True, pct=st["pct"], rev=st["rev"])
    publish_status(light=True)


def _on_vol_changed(m):
    publish_status(light=True)                                               # canvi fet per veu: ho veuen tots els familiars


bus.on("iaia.volum.changed", _on_vol_changed)


# ---- Missatges de veu (app <-> Iaia) ----
# app -> Pi:  cmd {type:"audio", id, i, n, size, sha, data(base64), from, mime, dur}  (trossos; la cua de la app és persistent)
#             cmd {type:"audio", op:"status", id}   -> ack {stage:"audio", ok, state|missing}
# Pi -> app:  ack {id, stage:"audio", ok, state:"received"}  quan l'àudio és complet, validat i desat
# app <- Pi:  cmd {type:"audio_get", id:<petició>, aid[, need:[i,...]]} -> ack {id:<petició>, stage:"audio_data", aid, i, n, data, sha, size}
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
    """Demana a la skill que anunciï i reprodueixi l'àudio original (una sola vegada). Mai bloqueja el pont."""
    if not bus_ok():
        return log("Àudio", aid, "desat; OVOS no respon: no es reprodueix")
    w = {"acc": threading.Event(), "done": threading.Event(), "res": {}}
    audio_waiters[aid] = w
    try:
        bus.emit(Message("iaia.audio.play", {"id": aid, "from": name, "path": AUD.path_of(aid)}))
        if not w["acc"].wait(PLAY_ACCEPT_S):
            bus.emit(Message("iaia.audio.cancel", {"id": aid}))        # cap skill l'ha agafat: que no soni més tard
            return log("Àudio", aid, "no acceptat per cap skill; queda sense reproduir")
        if w["done"].wait(PLAY_MAX_S):
            if w["res"].get("ok"):
                _audio_played(aid, int(time.time()))
            else:
                hist_update(aid, state="received", err=str(w["res"].get("error", ""))[:120] or None)
        else:
            bus.emit(Message("iaia.audio.cancel", {"id": aid}))
            log("Àudio", aid, "la reproducció no ha acabat a temps")
    finally:
        audio_waiters.pop(aid, None)


def _audio_played(aid, ts):
    """Reproducció correcta (estat tècnic). Idempotent: només compta si és posterior a l'última. NO implica confirmació."""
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
    """La persona gran ha dit que l'ha escoltat. No esborra res: l'àudio segueix disponible. Idempotent."""
    with hist_lock:
        it = next((i for i in hist_items if i.get("id") == aid and i.get("kind") == "audio" and i.get("dir") != "out"), None)
        if not it or it.get("conf") == "confirmed":
            return False
        it["conf"], it["tc"] = "confirmed", int(ts)
        _hist_save_locked()
    hist_publish()
    return True


def apply_audio_events():
    """Aplica la cua en disc d'estats fets per les skills (bústia, confirmacions de viva veu). Reintentable i idempotent."""
    n = 0
    for e in EVT.drain():
        try:
            aid, ts = str(e.get("id", "")), int(e.get("ts", time.time()))
            if e.get("ev") == "played":
                n += _audio_played(aid, ts)
            elif e.get("ev") == "confirm":
                n += _audio_confirmed(aid, ts)
        except Exception as ex:
            log("Esdeveniment d'àudio il·legible:", ex)
    return n


bus.on("iaia.audio.spool", lambda m: threading.Thread(target=apply_audio_events, daemon=True).start())


def do_audio(cmd):
    aid = str(cmd.get("id", ""))
    if not AUD.enabled(AUDIO_CONF):
        return audio_ack(aid, ok=False, error="desactivat", msg="Els missatges de veu estan desactivats a la Iaia.")
    if cmd.get("op") == "status":                     # l'app pregunta què falta d'una pujada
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
        log("Àudio rebutjat", aid, res.get("code"))
        return audio_ack(aid, ok=False, error=res.get("code", "error"), msg=res.get("msg", "No s'ha pogut rebre l'àudio."))
    if st == "exists":                                # reenviament després d'una reconnexió: no es duplica ni es torna a reproduir
        it = _audio_item(aid)
        return audio_ack(aid, ok=True, state=(it or {}).get("state", "received"), dur=(it or {}).get("dur"), dup=True)
    name = _from(cmd)
    hist_add({"id": aid, "kind": "audio", "dir": "in", "text": "Missatge de veu", "from": name, "dur": res["dur"],
              "size": res["size"], "mime": res["mime"], "state": "received", "conf": "pending", "t": int(time.time())})
    audio_ack(aid, ok=True, state="received", dur=res["dur"])
    log("Àudio rebut", aid, f"{res['dur']}s", name)
    _play_audio(aid, name)


def do_audio_get(cmd):
    rid = str(cmd.get("id", ""))
    aid = str(cmd.get("aid", ""))
    def fail(code, msg):
        client.publish(T_ACK, json.dumps({"id": rid, "stage": "audio_data", "aid": aid, "ok": False, "error": code, "msg": msg}), qos=1)
    if not AUD.enabled(AUDIO_CONF):
        return fail("desactivat", "Els missatges de veu estan desactivats a la Iaia.")
    if not _audio_item(aid):                         # només es serveixen àudios de l'historial d'aquesta Iaia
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
    """La skill ha gravat un missatge de veu de la persona gran: es converteix, es desa i s'afegeix a l'historial."""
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
    log("Àudios orfes esborrats:", _n)


def handle_cmd(payload: bytes):
    try:
        cmd = json.loads(payload)
        mid = cmd["id"]
    except Exception:
        return log("Comando ilegible, ignorado")
    if cmd.get("type") == "push":                                  # suscripciones Web Push: las gestiona el servicio iaia-push, no el puente
        return
    if cmd.get("type") == "rem":                                   # operaciones de recordatorios desde la app (cola persistente del móvil)
        return do_rem(cmd)
    if cmd.get("type") == "vol":                                   # volum general d'IAIA des de l'app
        return do_vol(cmd)
    if cmd.get("type") == "audio":                                 # missatge de veu des de l'app (trossos; no caduca: ve d'una cua persistent)
        return do_audio(cmd)
    if cmd.get("type") == "audio_get":                             # l'app demana un àudio de l'historial
        return do_audio_get(cmd)
    if cmd.get("type") == "msg_ack":                               # la app confirma que recibió un mensaje voluntario
        ev = app_waiters.get(str(mid))
        if ev:
            ev.set()
        return
    if cmd.get("type") == "ping":                                  # ping/pong: responde al instante y no habla
        if abs(time.time() - cmd.get("ts", time.time())) > 120:
            return ack(mid, stage="pong", ok=False, error="Ping caducado")
        log("Ping recibido")
        return ack(mid, stage="pong", ok=True, bus=bus_ok(), ver=VERSION, ts=int(time.time()))
    if cmd.get("type") == "ask" and str(cmd.get("text", "")).strip():
        if abs(time.time() - cmd.get("ts", time.time())) > 120:
            return ack(mid, stage="reply", ok=False, error="Mensaje caducado")
        hist_add({"id": mid, "kind": "call", "text": str(cmd["text"])[:MAX_CHARS], "from": _from(cmd), "state": "received"})
        ack(mid, stage="received")
        try:
            ask(mid, str(cmd["text"]))
            log("Llamada terminada:", str(cmd["text"])[:60])
        except Exception as e:
            log("Error en la llamada:", e)
            ack(mid, stage="reply", ok=False, error=str(e))
        return
    if cmd.get("type") != "say" or not str(cmd.get("text", "")).strip():
        return ack(mid, ok=False, error="Comando no válido")
    if abs(time.time() - cmd.get("ts", time.time())) > 120:      # evita repeticiones de mensajes viejos
        return ack(mid, ok=False, error="Mensaje caducado")
    hist_add({"id": mid, "kind": "say", "text": str(cmd["text"])[:MAX_CHARS], "from": _from(cmd), "state": "received"})
    ack(mid, stage="received")
    try:
        say(str(cmd["text"]))
        ack(mid, stage="said", ok=True)
        log("Dicho:", str(cmd["text"])[:60])
    except Exception as e:
        log("Error al hablar:", e)
        ack(mid, stage="said", ok=False, error=str(e))


def on_message(c, userdata, msg):
    threading.Thread(target=handle_cmd, args=(msg.payload,), daemon=True).start()


client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_connect_fail = on_connect_fail
client.on_message = on_message


def stop(*_):
    try:
        hist_publish()                                 # deja en el historial retenido los últimos datos antes de apagarse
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
    if m != rem_mtime:                                 # cambió el almacén de recordatorios (por si se perdió el evento del bus)
        rem_mtime = m
        changed = True
        scan_unconfirmed()
    apply_audio_events()                               # estats fets per les skills que no han arribat pel bus
    _v = VOL.get()["rev"]
    if _v != vol_last[0]:                               # canvi del volum que no ha arribat pel bus
        vol_last[0] = _v
        publish_status(light=True)
    if hb_n % 120 == 0:                                # cada hora: fitxers d'àudio sense missatge
        with hist_lock:
            AUD.sweep_orphans([i["id"] for i in hist_items if i.get("kind") == "audio"])
    if changed or hb_n % 10 == 0:                      # y cada 5 min, para que el historial retenido lleve datos técnicos recientes
        hist_publish()
