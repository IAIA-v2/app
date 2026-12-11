"""Simulated tests of spoken confirmation: fake clock, no OVOS. python3 test_confirm.py"""
import datetime as dt, sys
sys.path.insert(0, ".")
from zoneinfo import ZoneInfo
from ovos_skill_iaia_recordatoris import ops as O, confirm as CF
TZ = ZoneInfo("Europe/Madrid")
ok = bad = 0
def check(name, got, want):
    global ok, bad
    if got == want: ok += 1
    else: bad += 1; print("FAIL", name, "\n  got      :", got, "\n  expected :", want)
T0 = dt.datetime(2026, 12, 5, 10, 0, tzinfo=TZ)

def simulate(prio, answers, items=None, until=40 * 60, start=None, scale=1.0):
    """answers: {attempt_number: text}. Returns (items, [(time, attempt)], alerts)."""
    items = items if items is not None else [{"id": "r", "when": T0.isoformat(), "state": "pending", "prio": prio, "reason": "x", "rep": {"freq": "once"}}]
    log, alerts, now = [], [], start or T0
    while (now - T0).total_seconds() <= until:
        new, _ = O.fire_due(items, now, 300)
        for it, kind, k in O.due_steps(items, now, scale):
            if kind == "expire":
                O.expire(items[items.index(it)], now); alerts.append((now, it["id"]))
            else:
                O.mark_attempt(it, k, now); log.append((now.strftime("%H:%M"), it["id"], it["attempts"]))
                a = answers.get(it["attempts"])
                if a is not None and CF.is_confirmation(a): O.confirm(it, now)
        now += dt.timedelta(seconds=1)
    return items, log, alerts

for prio, exp in (("molt", ["10:00", "10:01", "10:02", "10:03", "10:04"]), ("important", ["10:00", "10:03", "10:06", "10:09", "10:12"]),
                  ("normal", ["10:00", "10:05", "10:10", "10:15"])):
    it, log, al = simulate(prio, {})
    check("hores " + prio, [l[0] for l in log], exp)
    check("límit " + prio + ": 1 alerta, sense confirmació", (len(al), it[0]["state"], it[0]["attempts"]), (1, "unconfirmed", len(exp)))
    check("límit " + prio + " a l'hora", al[0][0].strftime("%H:%M"), {"molt": "10:05", "important": "10:15", "normal": "10:20"}[prio])
# confirmation stops the repetitions
it, log, al = simulate("molt", {2: "Vale."})
check("confirma al 2n: s'atura", (len(log), it[0]["state"], len(al)), (2, "confirmed", 0))
it, log, al = simulate("normal", {1: "No", 2: "mmm", 3: "Ja ho he fet."})
check("no / soroll / sí", (len(log), it[0]["state"], len(al)), (3, "confirmed", 0))
it, log, al = simulate("normal", {1: "Gràcies per veure el vídeo", 2: "Música", 3: "encara no", 4: "no"})
check("soroll i negatives no confirmen", (it[0]["state"], len(al), it[0]["attempts"]), ("unconfirmed", 1, 4))
# normal default (voice/old without prio)
items = [{"id": "v", "when": T0.isoformat(), "state": "pending", "reason": "x"}]
it, log, al = simulate(None, {}, items=items)
check("sense prioritat = normal", (it[0]["prio"], len(log)), ("normal", 4))
# simultaneous: each confirmation goes to the right reminder; only one at a time
items = [{"id": "a", "when": T0.isoformat(), "state": "pending", "prio": "normal", "reason": "a"},
         {"id": "b", "when": T0.isoformat(), "state": "pending", "prio": "molt", "reason": "b"}]
it, log, al = simulate(None, {}, items=items, until=30 * 60)
check("simultanis: primer el més important", log[0][1], "b")
st = {i["id"]: i["state"] for i in it}
check("simultanis independents", st, {"a": "unconfirmed", "b": "unconfirmed"})
check("una alerta per cadascun", sorted(a[1] for a in al), ["a", "b"])
# recurring: each occurrence has its own state
items = [{"id": "d", "when": T0.isoformat(), "start": T0.isoformat(), "state": "pending", "prio": "molt", "reason": "p", "rep": {"freq": "daily", "interval": 1, "until": None}, "enabled": True}]
now = T0
O.fire_due(items, now, 300)
occ = [i for i in items if i.get("series") == "d"]
check("aparició pròpia en confirmació", (len(occ), occ[0]["state"], items[0]["state"], items[0]["when"][:10]), (1, "awaiting", "pending", "2026-12-06"))
O.confirm(occ[0], now)
now2 = T0 + dt.timedelta(days=1)
O.fire_due(items, now2, 300)
occ = [i for i in items if i.get("series") == "d"]
check("confirmar una no confirma les futures", sorted(i["state"] for i in occ), ["awaiting", "confirmed"])
# restart: lost attempts are not all played; a single current attempt
items = [{"id": "r", "when": T0.isoformat(), "state": "awaiting", "prio": "normal", "attempts": 1, "att_idx": 0, "fired_at": T0.isoformat()}]
st = O.due_steps(items, T0 + dt.timedelta(minutes=17), 1.0)
check("reinici: només l'intent actual", [(k, n) for _, k, n in st], [("attempt", 3)])
st = O.due_steps(items, T0 + dt.timedelta(minutes=40), 1.0)
check("reinici passat el límit: venç, sense confirmació falsa", [(k) for _, k, n in st], ["expire"])
O.expire(items[0], T0 + dt.timedelta(minutes=40))
check("no es confirma sol", items[0].get("confirmed_at"), None)
check("alerta pendent per enviar", bool(items[0].get("alert_sent")), False)
# alert text
t, x = O.alert_texts({"when": T0.isoformat(), "prio": "molt", "reason": "Prendre la pastilla"})
check("títol", t, "Recordatori molt important sense confirmar")
check("missatge", x, "No hem detectat confirmació que el teu familiar hagi atès el recordatori «Prendre la pastilla» (programat a les 10:00), després de 5 minuts. Comprova que estigui bé.")
# accelerated time (test): x10 -> many = 6 s
it, log, al = simulate("molt", {}, scale=10, until=30)
check("escala x10", ([l[0] for l in log], al[0][0].strftime("%H:%M:%S")), (["10:00", "10:00", "10:00", "10:00", "10:00"], "10:00:30"))
# --- "Not important": a single notice, no repeating or alert
items = [{"id": "n", "when": T0.isoformat(), "state": "pending", "prio": "no", "reason": "x", "rep": {"freq": "once"}}]
O.fire_due(items, T0, 300)
st = O.due_steps(items, T0, 1.0)
check("no important: un intent", [(k, n) for _, k, n in st], [("attempt", 0)])
O.mark_attempt(items[0], 0, T0); items[0]["state"] = "done"
check("no important: ja no repeteix", O.due_steps(items, T0 + dt.timedelta(minutes=30), 1.0), [])
items = [{"id": "n2", "when": T0.isoformat(), "state": "awaiting", "prio": "no", "att_idx": 0, "attempts": 1}]
check("no important: mai venç (reinici)", O.due_steps(items, T0 + dt.timedelta(hours=3), 1.0), [])
check("norm_prio accepta no", (O.norm_prio("no"), O.norm_prio("xx")), ("no", "normal"))
print("OK %d, FAILED %d" % (ok, bad)); sys.exit(1 if bad else 0)
