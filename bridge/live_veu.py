"""Prova en viu de «Vull enviar un missatge de veu» (parla pel altaveu real!).
Ús: live_veu.py <frase> <resposta1,resposta2,...|-> [wav a reproduir durant la gravació|-]
Injecta les respostes de confirmació pel bus quan la skill acaba de preguntar; reprodueix el wav perquè el micro el senti."""
import sys, time, subprocess, threading
from ovos_bus_client import MessageBusClient, Message
frase, resp, wav = sys.argv[1], [r for r in sys.argv[2].split(",") if r and r != "-"], (sys.argv[3] if len(sys.argv) > 3 else "-")
bus = MessageBusClient(); bus.run_in_thread(); time.sleep(1)
log, st = [], {"i": 0, "wav": False, "t_end": 0}
def on(m):
    log.append((round(time.time() - t0, 1), m.msg_type, str(m.data)[:90]))
def spk(m):
    log.append((round(time.time() - t0, 1), "speak", m.data.get("utterance", "")))
    if "Vols que l'envi" in m.data.get("utterance", "") or "Digues: envia" in m.data.get("utterance", ""):
        st["ask"] = True
def endspk(m):
    if st.pop("ask", False) and st["i"] < len(resp):
        r = resp[st["i"]]; st["i"] += 1
        def go():
            time.sleep(1.2); log.append((round(time.time() - t0, 1), "INJECT", r))
            bus.emit(Message("recognizer_loop:utterance", {"utterances": [r], "lang": "ca-es"}))
        threading.Thread(target=go, daemon=True).start()
def beg(m):
    if wav != "-" and not st["wav"]:
        st["wav"] = True
        def go():
            time.sleep(0.6); subprocess.run(["pw-play", "--volume", "1.0", wav], timeout=40)
        threading.Thread(target=go, daemon=True).start()
bus.on("speak", spk); bus.on("recognizer_loop:audio_output_end", endspk)
bus.on("iaia.audio.out", on); bus.on("iaia.audio.out.result", on)
bus.on("mycroft.mic.mute", on); bus.on("mycroft.mic.unmute", on)
bus.on("mycroft.audio.play_sound", on)
t0 = time.time()
bus.emit(Message("recognizer_loop:utterance", {"utterances": [frase], "lang": "ca-es"}))
# la gravació comença quan el mic es silencia
bus.on("mycroft.mic.mute", beg)
time.sleep(float(sys.argv[4]) if len(sys.argv) > 4 else 70)
for l in log: print(*l)
