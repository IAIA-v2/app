# Prova real contra el broker (WSS, Cloudflare): fa de «segon mòbil» amb el compte de la Pi. Els ids comencen per e2e- (no es publiquen).
import json, os, sys, time, base64, hashlib, subprocess, threading, ssl
import paho.mqtt.client as mqtt
C = json.load(open(os.path.expanduser("~/.config/iaia-bridge.json")))
ID, P = C["device_id"], C.get("prefix", "iaia")
acks = []
def on_msg(c, u, m):
    try: acks.append(json.loads(m.payload))
    except Exception: pass
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="e2e-app-" + str(int(time.time())), transport="websockets")
c.username_pw_set(C["username"], C["password"]); c.tls_set(); c.ws_set_options(path=C.get("ws_path", "/mqtt"))
c.on_message = on_msg; c.connect(C["host"], int(C["port"]), 30); c.loop_start()
c.subscribe([(f"{P}/{ID}/ack", 1), (f"{P}/{ID}/history", 1)]); time.sleep(1.5)
def wait(pred, t=40):
    t0 = time.time()
    while time.time() - t0 < t:
        for a in list(acks):
            if pred(a): return a
        time.sleep(0.2)
def mk(secs, name):
    p = f"/tmp/{name}"
    subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-f","lavfi","-i",f"anoisesrc=d={secs}:c=pink:a=0.3","-c:a","libopus","-b:a","32k",p], check=True); return p
CH = 36000
def upload(path, aid, who="Prova"):
    data = open(path,"rb").read(); sha = hashlib.sha256(data).hexdigest()
    parts = [data[k:k+CH] for k in range(0, len(data), CH)]
    for i, b in enumerate(parts):
        r = c.publish(f"{P}/{ID}/cmd", json.dumps({"type":"audio","id":aid,"i":i,"n":len(parts),"size":len(data),"sha":sha,"mime":"audio/webm","dur":0,"from":who,"data":base64.b64encode(b).decode()}), qos=1)
        r.wait_for_publish(15)
    return len(parts), len(data), sha
def download(aid, rid):
    c.publish(f"{P}/{ID}/cmd", json.dumps({"type":"audio_get","id":rid,"aid":aid}), qos=1)
    time.sleep(0.5); got = {}; t0 = time.time(); n = None
    while time.time() - t0 < 30:
        for a in list(acks):
            if a.get("id") == rid and a.get("stage") == "audio_data":
                if not a.get("ok"): return a
                got[a["i"]] = a; n = a["n"]; sha = a["sha"]
        if n and len(got) == n: break
        time.sleep(0.2)
    if not n or len(got) != n: return {"ok": False, "error": "timeout", "have": len(got), "n": n}
    raw = b"".join(base64.b64decode(got[i]["data"]) for i in range(n))
    return {"ok": hashlib.sha256(raw).hexdigest() == sha, "bytes": len(raw), "n": n}
res = {}
w = mk(60, "e2e60.webm"); print("subida 60 s:", end=" ")
t0 = time.time(); n, size, sha = upload(w, "e2e-test-60s"); print(n, "trozos", size, "bytes", round(time.time()-t0,1), "s")
a = wait(lambda a: a.get("id") == "e2e-test-60s" and a.get("stage") == "audio"); print("ack:", a)
d = download("e2e-test-60s", "e2e-get-0001"); print("descarga:", d)
# duplicado (reenvío tras reconexión)
upload(w, "e2e-test-60s"); a2 = wait(lambda a: a.get("id") == "e2e-test-60s" and a.get("dup")); print("duplicado:", a2)
# status de desconocido
c.publish(f"{P}/{ID}/cmd", json.dumps({"type":"audio","op":"status","id":"e2e-nope-001"}), qos=1)
print("status:", wait(lambda a: a.get("id") == "e2e-nope-001"))
# inexistente
print("get inexistente:", download("e2e-nope-001", "e2e-get-0002"))
c.loop_stop()
