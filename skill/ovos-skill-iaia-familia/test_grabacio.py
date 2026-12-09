"""Proves de grabacio.py sense micròfon: python3 test_grabacio.py"""
import os, sys, tempfile, threading, wave
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "ovos_skill_iaia_familia"))
import grabacio as G
ok = fail = 0
def chk(n, c):
    global ok, fail
    if c: ok += 1
    else: fail += 1; print("FALLA", n)
rng = np.random.default_rng(1)
def seg(s, amp):   # s segons de soroll d'amplitud amp
    return (rng.normal(0, amp, int(G.RATE * s))).astype(np.int16).tobytes()
def frames(pcm):
    for i in range(0, len(pcm) - G.FRAME_BYTES + 1, G.FRAME_BYTES):
        yield pcm[i:i + G.FRAME_BYTES]
fons, veu = 200, 3000
t = [0.0]
clock = lambda: t[0]
def run(pcm, **kw):
    def gen():
        for f in frames(pcm):
            t[0] += G.FRAME_S
            yield f
    t[0] = 0.0
    return G.analitza(gen(), now=clock, **kw)
p, m, v = run(seg(0.6, fons) + seg(3, veu) + seg(3, fons))
chk("final per silenci", m == "silenci" and 2.8 < v < 3.3 and 3.0 < len(p) / 2 / G.RATE < 5.5)
p, m, v = run(seg(12, fons))
chk("sense veu", m == "sense_veu" and p == b"")
p, m, v = run(seg(0.6, fons) + seg(0.2, veu) + seg(3, fons))
chk("massa curt", m == "curt" and p == b"")
p, m, v = run(seg(0.6, fons) + seg(75, veu))
chk("limit 60 s", m == "max" and len(p) / 2 / G.RATE <= 61)
p, m, v = run(seg(0.5, fons) + seg(1, veu) + seg(1.0, fons) + seg(1, veu) + seg(3, fons))
chk("pausa curta no talla", m == "silenci" and v > 1.8)
p, m, v = run(seg(0.5, 900) + seg(2, 6000) + seg(3, 900))      # sala sorollosa: el llindar s'adapta
chk("soroll alt", m == "silenci" and v > 1.5)
p, m, v = run(b"")
chk("sense trames", m == "sense_veu")
# grava() escriu wav i cancel·la
d = tempfile.mkdtemp(); f = os.path.join(d, "a.wav")
pcm = seg(0.6, fons) + seg(2, veu) + seg(3, fons)
src = ["python3", "-c", "import sys;sys.stdout.buffer.write(open(%r,'rb').read())" % os.path.join(d, "raw")]
open(os.path.join(d, "raw"), "wb").write(pcm)
r = G.grava(f, source=src)
chk("grava ok", r[0] and os.path.getsize(f) > 1000 and wave.open(f).getframerate() == 16000)
ev = threading.Event(); ev.set()
chk("cancel", G.grava(f, cancel=ev, source=src)[:2] == (False, "cancel"))
# confirmacions
for txt, esp in [("sí", "envia"), ("Vale", "envia"), ("d'acord", "envia"), ("Envia'l", "envia"), ("envia", "envia"),
                 ("no", "cancela"), ("cancel·la", "cancela"), ("deixa-ho", "cancela"), ("no l'enviïs", "cancela"),
                 ("torna a gravar", "repeteix"), ("no, torna a gravar-lo", "repeteix"), ("un altre cop", "repeteix"),
                 ("escolta'l", "escolta"), ("vull escoltar-lo", "escolta"), ("", None), ("avui fa sol", None), ("quina hora és", None), ("Vull enviar un missatge", None), ("vull enviar un missatge de veu", None), ("no sé si enviar-lo ara mateix", "cancela"), ("sí, envia-ho", "envia"), ("si", "envia"), ("endavant", "envia"), ("enviar", "envia"), ("En via", "envia"), ("Anbia", "envia"), ("En biol", "envia"), ("Un dia", "envia"), ("Enviar-lo", "envia"), ("bon dia", None), ("hola", None), ("adeu", None), ("vull enviar", None)]:
    chk("decideix %r" % txt, G.decideix(txt) == esp)
print("OK %d FALLES %d" % (ok, fail))
sys.exit(1 if fail else 0)
