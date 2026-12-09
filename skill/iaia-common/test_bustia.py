import sys, os, json, tempfile
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__))
from iaia_common import bustia as B, ordres as O
ok = fail = 0
def chk(n, got, esp):
    global ok, fail
    if got == esp: ok += 1
    else: fail += 1; print("FALLA", n, "->", repr(got), "esperat", repr(esp))
for t, e in [("Escolta els missatges", "msgs"), ("Reprodueix el primer missatge", "primer"), ("Posa'm l'últim missatge", "ultim"),
             ("Següent missatge", "seguent"), ("Missatge anterior", "anterior"), ("Torna'l a posar", "repeteix"),
             ("Escolta els missatges antics", "antics"), ("Quins recordatoris tinc?", "rec"), ("Digues-me els recordatoris d'avui", "rec_avui"),
             ("Quin és el pròxim recordatori?", "rec_proper"), ("Torna a la bústia", "bustia"), ("Tanca la bústia", "tanca"),
             ("Cancel·la", "tanca"), ("Sí", "si"), ("No", "no"), ("Continua", "continua"), ("els missatges", "msgs"), ("els recordatoris", "rec"),
             ("Vull escoltar els missatges", "msgs"), ("quina hora és", None), ("bon dia", None), ("", None), ("Tanca", "tanca"), ("Vale", "si"),
             ("no vull res", "tanca"), ("el següent", "seguent")]:
    chk("ordre %r" % t, O.parse(t), e)
# dades sintètiques
now = datetime(2026, 12, 9, 12, 0, tzinfo=B.TZ)
store = {"items": [
 {"id": "a", "when": "2026-12-09T13:54:00+01:00", "reason": "Sortir", "state": "pending", "enabled": True, "prio": "no", "rep": {"freq": "daily"}},
 {"id": "b", "when": "2026-12-10T09:05:00+01:00", "reason": "Bon dia", "state": "pending", "enabled": True, "prio": "molt", "rep": {"freq": "once"}},
 {"id": "c", "when": "2026-12-08T09:05:00+01:00", "reason": "Medicina", "state": "unconfirmed", "prio": "important", "rep": {"freq": "once"}},
 {"id": "d", "when": "2026-12-09T09:05:00+01:00", "reason": "fet", "state": "done", "rep": {"freq": "once"}},
 {"id": "e", "when": "2026-12-11T09:05:00+01:00", "reason": "off", "state": "pending", "enabled": False, "rep": {"freq": "once"}},
 {"id": "f", "when": "2026-12-12T09:05:00+01:00", "reason": "cancel", "state": "cancelled", "rep": {"freq": "once"}}]}
prog, pend = B.recordatoris(store, now)
chk("programats", [e["id"] for e in prog], ["a", "b"]); chk("pendents conf", [e["id"] for e in pend], ["c"])
chk("avui", [e["id"] for e in B.d_avui(prog, now)], ["a"])
chk("frase rec", B.frase_recordatori(prog[0], now), "avui a les 13:54: Sortir. Cada dia.")
chk("frase rec2", B.frase_recordatori(prog[1], now), "demà a les 09:05: Bon dia. Molt important.")
hist = {"items": [{"id": "x1", "kind": "audio", "dir": "in", "from": "Rubén", "conf": "pending", "t": int(datetime(2026,12,9,11,7,tzinfo=B.TZ).timestamp())},
                  {"id": "x2", "kind": "audio", "dir": "in", "from": "Anna", "conf": "confirmed", "t": 1},
                  {"id": "x3", "kind": "audio", "dir": "in", "from": "Pau", "state": "played", "t": 2},
                  {"id": "o1", "kind": "audio", "dir": "out", "t": 3}, {"id": "e2e-z", "kind": "audio", "dir": "in", "conf": "pending", "t": 4},
                  {"id": "m", "kind": "say", "text": "hola"}]}
p, a = B.missatges(hist, check_file=False)
chk("pendents veu", [i["id"] for i in p], ["x1"]); chk("antics (sense inventar confirmacions)", [i["id"] for i in a], ["x3", "x2"])
chk("frase missatge", B.frase_missatge(p[0], now), "Missatge de Rubén, d'avui a les 11:07.")
t, o = B.resum(p, a, prog, pend)
chk("resum", t, "Tens un missatge de veu pendent, un recordatori pendent de confirmar i dos recordatoris programats. També guardo dos missatges anteriors. Vols escoltar els missatges o consultar els recordatoris?")
t, o = B.resum([], [], [], [])
chk("buit", t, "Ara mateix no tens cap missatge pendent ni cap recordatori programat.")
t, o = B.resum([], a, [], [])
chk("només antics", o, ["antics"])
chk("quan ahir", B.quan(datetime(2026,12,8,10,0,tzinfo=B.TZ), now, prefix="d"), "d'ahir a les 10:00")
chk("quan altra", B.quan(datetime(2026,12,3,10,0,tzinfo=B.TZ), now, prefix="d"), "del dijous 3 de desembre a les 10:00")
print("OK %d FALLES %d" % (ok, fail)); sys.exit(1 if fail else 0)
