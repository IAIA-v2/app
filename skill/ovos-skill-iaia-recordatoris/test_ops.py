"""Tests of repetitions, time changes and operations (no OVOS): python3 test_ops.py"""
import datetime as dt, sys
sys.path.insert(0, ".")
from ovos_skill_iaia_recordatoris import recurrence as R, ops as O
TZ = R.TZ
def L(s): return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
ok = bad = 0
def check(name, got, want):
    global ok, bad
    if got == want: ok += 1
    else: bad += 1; print("FAIL", name, "\n  got      :", got, "\n  expected :", want)
def firsts(start, rep, n):
    out = []
    for o in R.occurrences(start, rep):
        out.append(o.strftime("%Y-%m-%d %H:%M")); 
        if len(out) == n: break
    return out
# --- repetition types
check("once", firsts(L("2026-12-01 09:00"), {"freq": "once"}, 3), ["2026-12-01 09:00"])
check("daily", firsts(L("2026-12-01 09:00"), {"freq": "daily"}, 3), ["2026-12-01 09:00", "2026-12-02 09:00", "2026-12-03 09:00"])
check("weekly", firsts(L("2026-12-01 09:00"), {"freq": "weekly"}, 3), ["2026-12-01 09:00", "2026-12-08 09:00", "2026-12-15 09:00"])
check("monthly 31", firsts(L("2026-01-31 09:00"), {"freq": "monthly"}, 4), ["2026-01-31 09:00", "2026-02-28 09:00", "2026-03-31 09:00", "2026-04-30 09:00"])
check("yearly 29feb", firsts(L("2028-02-29 09:00"), {"freq": "yearly"}, 3), ["2028-02-29 09:00", "2029-02-28 09:00", "2030-02-28 09:00"])
check("cada 2 dies", firsts(L("2026-12-01 09:00"), {"freq": "custom", "unit": "days", "interval": 2}, 3), ["2026-12-01 09:00", "2026-12-03 09:00", "2026-12-05 09:00"])
check("cada 3 setmanes", firsts(L("2026-12-01 09:00"), {"freq": "custom", "unit": "weeks", "interval": 3}, 3), ["2026-12-01 09:00", "2026-12-22 09:00", "2027-01-12 09:00"])
check("dl/dc/dv", firsts(L("2026-12-02 09:00"), {"freq": "custom", "unit": "weeks", "interval": 1, "days": [0, 2, 4]}, 5),
      ["2026-12-02 09:00", "2026-12-04 09:00", "2026-12-07 09:00", "2026-12-09 09:00", "2026-12-11 09:00"])
check("cada 2 setmanes dl i dv", firsts(L("2026-12-01 09:00"), {"freq": "custom", "unit": "weeks", "interval": 2, "days": [0, 4]}, 4),
      ["2026-12-04 09:00", "2026-12-14 09:00", "2026-12-18 09:00", "2026-12-28 09:00"])
check("cada 2 mesos", firsts(L("2026-12-15 09:00"), {"freq": "custom", "unit": "months", "interval": 2}, 3), ["2026-12-15 09:00", "2027-02-15 09:00", "2027-04-15 09:00"])
check("until", firsts(L("2026-12-01 09:00"), {"freq": "daily", "until": "2026-12-03"}, 10), ["2026-12-01 09:00", "2026-12-02 09:00", "2026-12-03 09:00"])
check("until abans", firsts(L("2026-12-05 09:00"), {"freq": "daily", "until": "2026-12-03"}, 10), [])
# --- time changes: the wall-clock time is kept
o = list(__import__("itertools").islice(R.occurrences(L("2026-03-27 09:00"), {"freq": "daily"}), 4))
check("DST març: 09:00 sempre", [x.strftime("%H:%M") for x in o], ["09:00"] * 4)
check("DST març: offset canvia", [x.utcoffset().total_seconds() / 3600 for x in o], [1, 1, 2, 2])   # the change is on 29 March 2026
o = list(__import__("itertools").islice(R.occurrences(L("2026-10-23 09:00"), {"freq": "daily"}), 5))
check("DST octubre: 09:00 sempre", [x.strftime("%H:%M") for x in o], ["09:00"] * 5)
check("DST octubre: offsets", [x.utcoffset().total_seconds() / 3600 for x in o], [2, 2, 1, 1, 1])  # the change is on 25 October
check("hora inexistent 02:30 -> 03:30", firsts(L("2026-03-28 02:30"), {"freq": "daily"}, 3), ["2026-03-28 02:30", "2026-03-29 03:30", "2026-03-30 02:30"])
check("hora repetida 02:30 octubre", firsts(L("2026-10-24 02:30"), {"freq": "daily"}, 3)[1], "2026-10-25 02:30")
check("dia de març = 23 h", (R.local_dt(dt.date(2026, 3, 29), dt.time(9)).astimezone(dt.timezone.utc) - R.local_dt(dt.date(2026, 3, 28), dt.time(9)).astimezone(dt.timezone.utc)).total_seconds() / 3600, 23.0)
check("dia d'octubre = 25 h", (R.local_dt(dt.date(2026, 10, 25), dt.time(9)).astimezone(dt.timezone.utc) - R.local_dt(dt.date(2026, 10, 24), dt.time(9)).astimezone(dt.timezone.utc)).total_seconds() / 3600, 25.0)
# --- descriptions
check("desc", R.describe({"freq": "custom", "unit": "weeks", "interval": 3, "days": [0, 4], "until": "2026-12-31"}), "Cada 3 setmanes (dl, dv) · fins al 31/12/2026")
check("desc2", R.describe({"freq": "daily"}), "Cada dia")
for bad_rep in ({"freq": "x"}, {"freq": "daily", "interval": 0}, {"freq": "daily", "until": "no"}, {"freq": "custom", "unit": "anys"}):
    try: R.norm_rep(bad_rep); check("invalid " + str(bad_rep), "acceptat", "ValueError")
    except ValueError: ok += 1
# --- operations
now = L("2026-11-30 12:00"); items = []; applied = {}
def op(**k): return O.apply_op(items, applied, k, now)
r, ch = op(opid="o1", op="add", rid="r1", reason="Visita al metge", when_local="2026-12-01T10:00", rep={"freq": "once"})
check("add ok", (r["ok"], r["item"]["when"][:16], r["item"]["rev"]), (True, "2026-12-01T10:00", 1))
r2, ch2 = op(opid="o1", op="add", rid="r1", reason="Visita al metge", when_local="2026-12-01T10:00", rep={"freq": "once"})
check("duplicat (mateix opid)", (len(items), r2.get("dup")), (1, True))
r, _ = op(opid="o2", op="add", rid="r1", when_local="2026-12-01T10:00")                    # same rid, different opid
check("duplicat (mateix rid)", len(items), 1)
r, _ = op(opid="o3", op="add", rid="r2", when_local="2026-11-29T10:00", rep={"freq": "once"})
check("passat", (r["ok"], r["error"]), (False, "passat"))
r, _ = op(opid="o4", op="edit", rid="r1", rev=1, reason="Visita al dentista", when_local="2026-12-02T11:30")
check("edit", (r["ok"], r["item"]["reason"], r["item"]["when"][:16], r["item"]["rev"]), (True, "Visita al dentista", "2026-12-02T11:30", 2))
r, _ = op(opid="o5", op="edit", rid="r1", rev=1, reason="Un altre")
check("conflicte (rev antiga)", (r["ok"], r["error"], r["item"]["reason"]), (False, "conflicte", "Visita al dentista"))
r, _ = op(opid="o6", op="toggle", rid="r1", enabled=False)
check("desactivar", (r["ok"], r["item"]["enabled"], r["item"]["rev"]), (True, False, 3))
r, _ = op(opid="o7", op="toggle", rid="r1", enabled=True)
check("activar", (r["ok"], r["item"]["enabled"]), (True, True))
r, _ = op(opid="o8", op="add", rid="r3", reason="Pastilla", when_local="2026-12-01T09:00", rep={"freq": "daily"})
r, _ = op(opid="o9", op="cancel", rid="r3", scope="one")
check("cancel·la una aparició", (r["ok"], r["item"]["state"], r["item"]["when"][:16]), (True, "pending", "2026-12-02T09:00"))
r, _ = op(opid="o10", op="cancel", rid="r3", scope="all")
check("cancel·la tota la repetició", (r["ok"], r["item"]["state"]), (True, "cancelled"))
r, _ = op(opid="o11", op="cancel", rid="r3", scope="all")
check("cancel idempotent", r["ok"], True)
r, _ = op(opid="o12", op="edit", rid="zz", reason="x")
check("no trobat", r["error"], "no_trobat")
# --- recurring with a month of age: dailies from weeks ago do not all sound
items.append({"id": "d1", "when": "2026-11-20T09:00:00+01:00", "start": "2026-11-20T09:00:00+01:00", "reason": "x", "state": "pending",
              "rep": {"freq": "daily", "interval": 1, "until": None}, "enabled": True, "rev": 1})
due, ch = O.fire_due(items, now, 300)
d1 = next(i for i in items if i["id"] == "d1")
check("recurrent endarrerit: no sona", (len(due), d1["when"][:16], d1["state"]), (0, "2026-12-01T09:00", "pending"))
now2 = L("2026-12-01 09:01")
due, ch = O.fire_due(items, now2, 300)
check("recurrent a l'hora: sona 1 cop i avança", (len(due), d1["when"][:16], any(i.get("series") == "d1" for i in items)), (1, "2026-12-02T09:00", True))
due, ch = O.fire_due(items, now2, 300)
check("no es repeteix", len(due), 0)
items.append({"id": "p1", "when": "2026-11-30T08:00:00+01:00", "reason": "x", "state": "pending"})         # old format (without rep/enabled)
due, ch = O.fire_due(items, now, 300)
check("puntual vençut (apagada): no sona, missed", (len(due), next(i for i in items if i["id"] == "p1")["state"]), (0, "missed"))
items.append({"id": "p2", "when": "2026-11-30T11:59:00+01:00", "reason": "x", "state": "pending", "enabled": False})
due, ch = O.fire_due(items, now, 300)
check("desactivat: no sona", (len(due), next(i for i in items if i["id"] == "p2")["state"]), (0, "missed"))
items.append({"id": "p3", "when": "2026-11-30T11:59:30+01:00", "reason": "x", "state": "pending"})
due, ch = O.fire_due(items, now, 300)
check("puntual a l'hora: sona", (len(due), next(i for i in items if i["id"] == "p3")["state"]), (1, "awaiting"))
# --- reminder sound
r, _ = op(opid="s1", op="add", rid="sn1", reason="so", when_local="2026-12-05T10:00", rep={"freq": "daily"}, snd="campana")
check("add amb so", r["item"]["snd"], "campana")
r, _ = op(opid="s2", op="add", rid="sn2", reason="so", when_local="2026-12-05T10:00")
check("add sense so = defecte", r["item"]["snd"], "defecte")
r, _ = op(opid="s3", op="add", rid="sn3", reason="so", when_local="2026-12-05T10:00", snd="inventat")
check("so desconegut = defecte", r["item"]["snd"], "defecte")
r, _ = op(opid="s4", op="edit", rid="sn1", rev=1, snd="melodia")
check("edit canvia el so", r["item"]["snd"], "melodia")
r, _ = op(opid="s5", op="edit", rid="sn1", rev=2, reason="altre")
check("edit sense snd el conserva", r["item"]["snd"], "melodia")
items.append({"id": "sr", "when": "2026-11-30T11:59:30+01:00", "start": "2026-11-30T11:59:30+01:00", "reason": "x", "state": "pending",
              "rep": {"freq": "daily", "interval": 1, "until": None}, "enabled": True, "rev": 1, "snd": "suau"})
due, ch = O.fire_due(items, now, 300)
sr = next(i for i in items if i["id"] == "sr")
check("recurrent: aparició i sèrie mantenen el so", (due[-1]["snd"], sr["snd"]), ("suau", "suau"))
check("antic sense snd -> defecte", O.public({"id": "a", "when": "x", "state": "done"})["snd"], "defecte")
# --- importance (only stored)
r, _ = op(opid="p1", op="add", rid="pr1", reason="x", when_local="2026-12-05T10:00", prio="molt")
check("add amb importància", r["item"]["prio"], "molt")
r, _ = op(opid="p2", op="add", rid="pr2", reason="x", when_local="2026-12-05T10:00")
check("sense importància = normal", r["item"]["prio"], "normal")
r, _ = op(opid="p3", op="edit", rid="pr1", rev=1, prio="important")
check("edit canvia la importància", r["item"]["prio"], "important")
r, _ = op(opid="p4", op="edit", rid="pr1", rev=2, reason="altre")
check("edit sense prio la conserva", r["item"]["prio"], "important")
check("valor desconegut = normal", O.norm_prio("xx"), "normal")
# --- "I'll take care of it" (app)
items.append({"id": "tk", "when": "2026-11-30T09:00:00+01:00", "reason": "pastilla", "state": "unconfirmed", "prio": "molt"})
r, _ = op(opid="t1", op="take", rid="tk")
check("take sense nom", r["error"], "invalid")
r, ch = op(opid="t2", op="take", rid="tk", **{"from": "  Maria  "})
check("take", (r["ok"], r["item"]["taken_by"], bool(r["item"]["taken_at"]), ch), (True, "Maria", True, True))
r, _ = op(opid="t3", op="take", rid="tk", **{"from": "Joan"})
check("take: guanya el primer", (r["error"], r["msg"], r["item"]["taken_by"]), ("agafat", "Maria ja se n'ocupa.", "Maria"))
r, _ = op(opid="t4", op="take", rid="tk", **{"from": "Maria"})
check("take repetit pel mateix", (r["ok"], r["item"]["taken_by"]), (True, "Maria"))
items.append({"id": "tk2", "when": "2026-12-05T09:00:00+01:00", "reason": "x", "state": "pending"})
r, _ = op(opid="t5", op="take", rid="tk2", **{"from": "Joan"})
check("take només sense confirmar", r["error"], "invalid")
r, _ = op(opid="t6", op="take", rid="no-hi-es", **{"from": "Joan"})
check("take inexistent", r["error"], "no_trobat")
print("OK %d, FAILED %d" % (ok, bad)); sys.exit(1 if bad else 0)
