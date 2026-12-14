"""App operations on reminders (pure logic, no OVOS or MQTT).

The skill applies them under its lock on the same list it uses for voice reminders:
there are not two systems. Each operation carries a unique id (`opid`); the Pi remembers the result of those already applied and, if
the same operation arrives twice (MQTT redelivery, phone queue), it returns the same result without repeating it.

Operations (op["op"]):
  add     rid, reason, when_local ("YYYY-MM-DDTHH:MM", Madrid time), rep
  edit    rid, rev (revision the app saw), reason?, when_local?, rep?
  toggle  rid, enabled
  cancel  rid, scope = "all" | "one" (only the next occurrence of a recurring one)
  take    rid, from (a family member takes care of an unconfirmed reminder; the first one wins)
Result: {"ok": True, "rid", "item"} or {"ok": False, "error": code, "msg": text in Catalan, "item"?}.
Codes: passat, invalid, no_trobat, conflicte, ja_executat, agafat."""
import datetime as dt

from . import recurrence as R

OPS_KEEP = 300
SONS = ("defecte", "campana", "suau", "digital", "melodia", "alerta")   # "defecte" = res/avis.wav (the previous one); the rest, res/so/<id>.wav


def norm_snd(v):
    return v if v in SONS else "defecte"


# Importance: (seconds between notices, limit seconds from the original time). Only configured from the app.
PRIOS = {"normal": (300, 1200), "important": (180, 900), "molt": (60, 300)}
SENSE_REPETIR = "no"        # "Not important": said only once, without listening, without repeating and without alerting the family
PRIO_TITOL = {"normal": "Recordatori", "important": "Recordatori important", "molt": "Recordatori molt important"}


def norm_prio(v):
    return v if (v in PRIOS or v == SENSE_REPETIR) else "normal"
MAX_REASON = 200


def public(it):
    """Fields of a reminder that the apps see."""
    return {"id": it["id"], "when": it["when"], "reason": it.get("reason") or "", "state": it["state"],
            "rep": it.get("rep") or {"freq": "once"}, "enabled": it.get("enabled", True), "rev": it.get("rev", 1),
            "src": it.get("src", "voice"), "series": it.get("series", ""), "fired": it.get("fired_at", ""), "snd": norm_snd(it.get("snd")),
            "prio": norm_prio(it.get("prio")), "attempts": it.get("attempts", 0), "confirmed": it.get("confirmed_at", ""), "alert": bool(it.get("alert_sent")),
            "taken_by": it.get("taken_by", ""), "taken_at": it.get("taken_at", "")}


def _err(code, msg, item=None):
    r = {"ok": False, "error": code, "msg": msg}
    if item is not None:
        r["item"] = public(item)
    return r


def _parse_local(s):
    try:
        d = dt.datetime.strptime(str(s)[:16], "%Y-%m-%dT%H:%M")
    except Exception:
        raise ValueError("when_local")
    return R.local_dt(d.date(), d.time())


def _first(start, rep, now):
    """First valid occurrence from now on (the initial one if it has not passed yet)."""
    return R.next_after(start, rep, now, inclusive=False)


def _find(items, rid):
    return next((i for i in items if i["id"] == rid), None)


def apply_op(items, applied, op, now):
    """Applies `op` on `items` (modifies the list) and records the result in `applied`. Returns (result, changed)."""
    opid = str(op.get("opid") or "")
    if opid and opid in applied:
        return dict(applied[opid]["res"], dup=True), False
    try:
        res, changed = _apply(items, op, now)
    except ValueError:
        res, changed = _err("invalid", "Dades no vàlides."), False
    if opid:
        applied[opid] = {"t": int(now.timestamp()), "res": res}
        if len(applied) > OPS_KEEP:
            for k in sorted(applied, key=lambda k: applied[k]["t"])[:len(applied) - OPS_KEEP]:
                applied.pop(k, None)
    return res, changed or bool(opid)


def _apply(items, op, now):
    kind, rid = op.get("op"), str(op.get("rid") or "")
    if not rid:
        return _err("invalid", "Falta l'identificador."), False
    it = _find(items, rid)
    if kind == "add":
        if it is not None:
            return {"ok": True, "rid": rid, "item": public(it)}, False
        reason = " ".join(str(op.get("reason") or "").split())[:MAX_REASON]
        rep = R.norm_rep(op.get("rep"))
        start = _parse_local(op.get("when_local"))
        nxt = _first(start, rep, now)
        if nxt is None:
            return _err("passat", "La data i l'hora ja han passat."), False
        it = {"id": rid, "when": nxt.isoformat(), "start": start.isoformat(), "reason": reason or None, "created": now.isoformat(),
              "state": "pending", "text": "(app)", "rep": rep, "enabled": True, "rev": 1, "src": "app", "snd": norm_snd(op.get("snd")), "prio": norm_prio(op.get("prio"))}
        items.append(it)
        return {"ok": True, "rid": rid, "item": public(it)}, True
    if it is None:
        return _err("no_trobat", "Aquest recordatori ja no existeix."), False
    if kind == "take":                       # no `rev` check: taking care does not overwrite anything
        name = " ".join(str(op.get("from") or "").split())[:30]
        if not name:
            return _err("invalid", "Falta el teu nom."), False
        if it["state"] != "unconfirmed":
            return _err("invalid", "Aquest recordatori no està pendent d'atendre.", it), False
        if it.get("taken_by"):
            if it["taken_by"] == name:
                return {"ok": True, "rid": rid, "item": public(it)}, False
            return _err("agafat", "%s ja se n'ocupa." % it["taken_by"], it), False
        it["taken_by"], it["taken_at"] = name, now.isoformat()
        return {"ok": True, "rid": rid, "item": public(it)}, True
    if kind == "cancel":
        if it["state"] == "cancelled":
            return {"ok": True, "rid": rid, "item": public(it)}, False
        if it["state"] == "awaiting":                       # in the middle of notifying: it is cancelled and the repetitions stop
            it["state"], it["cancelled_at"], it["rev"] = "cancelled", now.isoformat(), it.get("rev", 1) + 1
            return {"ok": True, "rid": rid, "item": public(it)}, True
        if it["state"] != "pending":
            return _err("ja_executat", "Aquest recordatori ja s'ha executat.", it), False
        if op.get("scope") == "one" and (it.get("rep") or {}).get("freq", "once") != "once":
            start = dt.datetime.fromisoformat(it.get("start") or it["when"])
            nxt = R.next_after(start, it["rep"], dt.datetime.fromisoformat(it["when"]))
            if nxt is not None:
                it["when"] = nxt.isoformat()
                it["rev"] = it.get("rev", 1) + 1
                return {"ok": True, "rid": rid, "item": public(it)}, True
        it["state"] = "cancelled"
        it["cancelled_at"] = now.isoformat()
        it["rev"] = it.get("rev", 1) + 1
        return {"ok": True, "rid": rid, "item": public(it)}, True
    if it["state"] != "pending":
        return _err("ja_executat", "Aquest recordatori ja s'ha executat o s'ha cancel·lat.", it), False
    base = op.get("rev")
    if base is not None and int(base) != it.get("rev", 1):
        return _err("conflicte", "Un altre familiar ha modificat aquest recordatori. Revisa'l abans de canviar-lo.", it), False
    if kind == "toggle":
        en = bool(op.get("enabled"))
        if en == it.get("enabled", True):
            return {"ok": True, "rid": rid, "item": public(it)}, False
        if en:
            start = dt.datetime.fromisoformat(it.get("start") or it["when"])
            nxt = R.next_after(start, it.get("rep") or {"freq": "once"}, now)
            if nxt is None:
                return _err("passat", "La data i l'hora ja han passat; edita'l per posar-ne una de nova.", it), False
            it["when"] = nxt.isoformat()
        it["enabled"] = en
        it["rev"] = it.get("rev", 1) + 1
        return {"ok": True, "rid": rid, "item": public(it)}, True
    if kind == "edit":
        if "reason" in op:
            it["reason"] = " ".join(str(op.get("reason") or "").split())[:MAX_REASON] or None
            it["src"] = "app"
        if "snd" in op:
            it["snd"] = norm_snd(op.get("snd"))
        if "prio" in op:
            it["prio"] = norm_prio(op.get("prio"))
        rep = R.norm_rep(op["rep"]) if "rep" in op else (it.get("rep") or {"freq": "once"})
        if "when_local" in op or "rep" in op:
            start = _parse_local(op["when_local"]) if "when_local" in op else dt.datetime.fromisoformat(it.get("start") or it["when"])
            nxt = _first(start, rep, now)
            if nxt is None:
                return _err("passat", "La data i l'hora ja han passat.", it), False
            it["start"], it["when"], it["rep"] = start.isoformat(), nxt.isoformat(), rep
        it["rev"] = it.get("rev", 1) + 1
        return {"ok": True, "rid": rid, "item": public(it)}, True
    return _err("invalid", "Operació desconeguda."), False


def fire_due(items, now, max_retard_s):
    """Reviews the overdue pending ones. Returns (new_awaiting_confirmation, changed). Marks the state BEFORE the skill speaks (never two notices).

        - One-off overdue within tolerance and enabled: becomes "awaiting" (pending confirmation). Overdue earlier (the Pi was off)
          or disabled: "missed" (not done), without sounding.
        - Recurring: if the occurrence is recent and enabled, an "awaiting" record of that occurrence is created (with its own
          confirmation state); the series jumps to the next valid occurrence. If there are no more, the series ends (done)."""
    new, changed = [], False
    for it in items:
        if it.get("state") != "pending":
            continue
        when = dt.datetime.fromisoformat(it["when"])
        if when > now:
            continue
        late = (now - when).total_seconds()
        fire = late <= max_retard_s and it.get("enabled", True)
        rep = it.get("rep") or {"freq": "once"}
        changed = True
        if rep.get("freq", "once") == "once":
            if fire:
                _to_awaiting(it, now)
                new.append(it)
            else:
                it["state"] = "missed"
            it["rev"] = it.get("rev", 1) + 1
            continue
        if fire:
            occ = {"id": "%s-%s" % (it["id"], when.strftime("%Y%m%d%H%M")), "when": it["when"], "reason": it.get("reason"),
                   "created": it.get("created"), "rep": {"freq": "once"}, "src": it.get("src", "voice"), "series": it["id"],
                   "snd": norm_snd(it.get("snd")), "prio": norm_prio(it.get("prio"))}
            _to_awaiting(occ, now)
            items.append(occ)
            new.append(occ)
        start = dt.datetime.fromisoformat(it.get("start") or it["when"])
        nxt = R.next_after(start, rep, now)
        if nxt is None:
            it["state"], it["fired_at"] = "done", now.isoformat()
        else:
            it["when"] = nxt.isoformat()
        it["rev"] = it.get("rev", 1) + 1
    return new, changed


def _to_awaiting(it, now):
    it["state"], it["fired_at"] = "awaiting", now.isoformat()
    it["attempts"], it["att_idx"] = 0, -1
    it["prio"] = norm_prio(it.get("prio"))


def due_steps(items, now, scale=1.0):
    """Pending confirmation steps: [(record, "attempt"|"expire", k)] sorted (most important first, then oldest).

        Attempts are counted from the ORIGINAL time (when + k*interval): no drift. Lost ones (skill busy, Pi
        restarted) are NOT recovered: only the current one is done."""
    out = []
    for it in items:
        if it.get("state") != "awaiting":
            continue
        if norm_prio(it.get("prio")) == SENSE_REPETIR:       # a single notice, never overdue nor alert
            if it.get("att_idx", -1) < 0:
                out.append((it, "attempt", 0))
            continue
        every, limit = (x / scale for x in PRIOS[norm_prio(it.get("prio"))])
        el = (now - dt.datetime.fromisoformat(it["when"])).total_seconds()
        if el >= limit:
            out.append((it, "expire", 0))
        else:
            k = max(0, int(el // every))
            if k > it.get("att_idx", -1):
                out.append((it, "attempt", k))
    rank = {"molt": 0, "important": 1, "normal": 2, SENSE_REPETIR: 3}
    out.sort(key=lambda x: (rank[norm_prio(x[0].get("prio"))], x[0]["when"]))
    return out


def mark_attempt(it, k, now):
    it["att_idx"], it["attempts"] = k, it.get("attempts", 0) + 1
    it["last_attempt"] = now.isoformat()


def confirm(it, now):
    it["state"], it["confirmed_at"] = "confirmed", now.isoformat()


def expire(it, now):
    """Limit without spoken confirmation. The alert to the family is marked as sent (`alert_sent`) only once it has been emitted."""
    it["state"], it["expired_at"] = "unconfirmed", now.isoformat()


def alert_texts(it):
    """Title and message of the alert to the family. It only says that NO spoken confirmation was received (not that it was not done)."""
    p = norm_prio(it.get("prio"))
    limit_min = PRIOS[p][1] // 60
    hh = dt.datetime.fromisoformat(it["when"]).astimezone(R.TZ).strftime("%H:%M")
    title = PRIO_TITOL[p] + " sense confirmar"
    reason = (it.get("reason_shown") or it.get("reason") or "").strip().rstrip(".")
    what = "el recordatori «%s» (programat a les %s)" % (reason, hh) if reason else "el recordatori programat a les %s" % hh
    text = ("No hem detectat confirmació que el teu familiar hagi atès %s, després de %d minuts. "
            "Comprova que estigui bé.") % (what, limit_min)
    return title, text
