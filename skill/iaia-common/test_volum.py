import os, sys, tempfile, threading
sys.path.insert(0, os.path.dirname(__file__))
from iaia_common import volum as V
d = tempfile.mkdtemp(); V.DIR = d; V.PATH = os.path.join(d, "volum.json"); V.LOCK = os.path.join(d, ".lock")
ok = fail = 0
def chk(n, g, w):
    global ok, fail
    if g == w: ok += 1
    else: fail += 1; print("FAIL", n, "->", g, "expected", w)
chk("defecte 50", V.pct(), 50)
chk("gain veu 50 = 0.50 (com abans)", V.gain("veu"), 0.5); chk("gain audio 50 = 0.30 (com abans)", V.gain("audio"), 0.3); chk("gain avis 50 = 0.22 (com abans)", V.gain("avis"), 0.22)
V.set_pct(70, "t"); chk("set 70", V.pct(), 70); chk("persisteix (fitxer)", V._read()["pct"], 70)
chk("+10", V.change(10, "t")["pct"], 80); chk("-10", V.change(-10, "t")["pct"], 70)
chk("límit alt", V.set_pct(500, "t")["pct"], 100); chk("límit baix", V.set_pct(-20, "t")["pct"], 0); chk("valor absurd", V.set_pct("x", "t")["pct"], 50)
V.set_pct(100, "t"); chk("sostre veu", V.gain("veu"), 0.9); chk("sostre audio", V.gain("audio"), 0.55); chk("avis al 100 %", V.gain("avis"), 0.44)
V.set_pct(0, "t"); chk("0 % no és mut (veu)", V.gain("veu") > 0, True); chk("0 % avís audible", V.gain("avis") >= 0.12, True)
chk("pujar des de 0", V.change(10, "t")["pct"], 10)
chk("reset = 50", V.reset("t")["pct"], 50)
r = V.get()["rev"]; V.set_pct(50, "t"); chk("rev puja", V.get()["rev"], r + 1)
open(V.PATH, "w").write("{trencat"); chk("fitxer corrupte -> 50", V.pct(), 50)
os.remove(V.PATH); chk("sense fitxer -> 50", V.pct(), 50)
# concurrency: 20 threads changing +10/-10 at once end up consistent (no out-of-range value, consecutive rev)
V.set_pct(50, "t"); r0 = V.get()["rev"]
ts = [threading.Thread(target=lambda i=i: V.change(1 if i % 2 else -1, "t")) for i in range(20)]
[t.start() for t in ts]; [t.join() for t in ts]
chk("concurrència: rev +20", V.get()["rev"], r0 + 20); chk("concurrència: 50", V.pct(), 50)
chk("paraules", [V.words(p) for p in (0, 50, 70, 100, 25)], ["zero", "cinquanta", "setanta", "cent", "vint-i-cinc"])
chk("permisos 600", oct(os.stat(V.PATH).st_mode & 0o777), "0o600") if os.path.exists(V.PATH) else V.set_pct(50, "t")
chk("permisos 600", oct(os.stat(V.PATH).st_mode & 0o777), "0o600")
print("OK %d FAILED %d" % (ok, fail)); sys.exit(1 if fail else 0)
