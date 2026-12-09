import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from iaia_common.nombres import percentatge as P
ok = fail = 0
for t, e in [("Posa el volum al cinquanta per cent", 50), ("posa el volum al setanta per cent", 70), ("Posa el volum al 30 %", 30), ("Vull el volum al 80 %", 80),
             ("Puja el volum fins al 60 %", 60), ("posa el volum al vint-i-cinc per cent", 25), ("al cent per cent", 100), ("posa el volum al zero per cent", 0),
             ("posa el volum al 100", 100), ("posa el volum al noranta", 90), ("posa el volum a deu", 10), ("posa el volum al 150", None),
             ("posa el volum al quaranta-cinc per cent", 45), ("posa el volum", None), ("Posa el volum al 7 per cent", 7), ("posa el volum al setze per cent", 16),
             ("posa el volum al trenta per cent", 30), ("posa el volum al 55%", 55)]:
    r = P(t)
    if r == e: ok += 1
    else: fail += 1; print("FALLA", t, r, e)
print("OK %d FALLES %d" % (ok, fail)); sys.exit(1 if fail else 0)
