"""Operacions de l'app sobre els recordatoris (lògica pura, sense OVOS ni MQTT).

La skill les aplica sota el seu pany sobre la mateixa llista que fa servir per als recordatoris per veu:
no hi ha dos sistemes. Cada operació porta un id únic (`opid`); la Pi recorda el resultat de les ja aplicades i, si
la mateixa operació arriba dues vegades (reentrega MQTT, cua del mòbil), torna el mateix resultat sense repetir-la.

Operacions (op["op"]):
  add     rid, reason, when_local ("YYYY-MM-DDTHH:MM", hora de Madrid), rep
  edit    rid, rev (revisió que veia l'app), reason?, when_local?, rep?
  toggle  rid, enabled
  cancel  rid, scope = "all" | "one" (només la propera aparició d'un recurrent)
Resultat: {"ok": True, "rid", "item"} o {"ok": False, "error": codi, "msg": text en català, "item"?}.
Codis: passat, invalid, no_trobat, conflicte, ja_executat.
"""
import datetime as dt

from . import recurrence as R

OPS_KEEP = 300
SONS = ("defecte", "campana", "suau", "digital", "melodia", "alerta")   # «defecte» = res/avis.wav (el d'abans); la resta, res/so/<id>.wav


def norm_snd(v):
    return v if v in SONS else "defecte"


# Importància: (segons entre avisos, segons de límit des de l'hora original). Només es configura des de l'app.
PRIOS = {"normal": (300, 1200), "important": (180, 900), "molt": (60, 300)}
SENSE_REPETIR = "no"        # «No important»: es diu una sola vegada, sense escoltar, sense repetir i sense alerta als familiars
PRIO_TITOL = {"normal": "Recordatori", "important": "Recordatori important", "molt": "Recordatori molt important"}


def norm_prio(v):
    return v if (v in PRIOS or v == SENSE_REPETIR) else "normal"
MAX_REASON = 200


def public(it):
    """Camps d'un recordatori que veuen les apps."""
    return {"id": it["id"], "when": it["when"], "reason": it.get("reason") or "", "state": it["state"],
            "rep": it.get("rep") or {"freq": "once"}, "enabled": it.get("enabled", True), "rev": it.get("rev", 1),
            "src": it.get("src", "voice"), "series": it.get("series", ""), "fired": it.get("fired_at", ""), "snd": norm_snd(it.get("snd")),
            "prio": norm_prio(it.get("prio")), "attempts": it.get("attempts", 0), "confirmed": it.get("confirmed_at", ""), "alert": bool(it.get("alert_sent"))}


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
    """Primera aparició vàlida a partir d'ara (la inicial si encara no ha passat)."""
    return R.next_after(start, rep, now, inclusive=False)


def _find(items, rid):
    return next((i for i in items if i["id"] == rid), None)


def apply_op(items, applied, op, now):
    """Aplica `op` sobre `items` (modifica la llista) i registra el resultat a `applied`. Retorna (resultat, canviat)."""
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
    if kind == "cancel":
        if it["state"] == "cancelled":
            return {"ok": True, "rid": rid, "item": public(it)}, False
        if it["state"] == "awaiting":                       # a mig avisar: es cancel·la i s'aturen les repeticions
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
    """Revisa els pendents vençuts. Retorna (nous_en_confirmació, canviat). Marca l'estat ABANS que la skill parli (mai dos avisos).

    - Puntual vençut dins la tolerància i activat: passa a «awaiting» (pendent de confirmació). Vençut abans (la Pi estava apagada)
      o desactivat: «missed» (no realitzat), sense sonar.
    - Recurrent: si l'aparició és recent i està activat, es crea un registre «awaiting» d'aquella aparició (amb el seu propi estat
      de confirmació); la sèrie salta a la propera aparició vàlida. Si no n'hi ha més, la sèrie acaba (done).
    """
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
    """Passos pendents de la confirmació: [(registre, "attempt"|"expire", k)] ordenats (més important primer, després més antic).

    Els intents es compten des de l'hora ORIGINAL (when + k·interval): sense deriva. Si n'hi ha de perduts (skill ocupada, Pi
    reiniciada) NO es recuperen: només es fa l'actual."""
    out = []
    for it in items:
        if it.get("state") != "awaiting":
            continue
        if norm_prio(it.get("prio")) == SENSE_REPETIR:       # un sol avís, mai venç ni alerta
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
    """Límit sense confirmació verbal. L'alerta als familiars es marca com a enviada (`alert_sent`) només quan s'ha emès."""
    it["state"], it["expired_at"] = "unconfirmed", now.isoformat()


def alert_texts(it):
    """Títol i missatge de l'alerta als familiars. Només diu que NO s'ha rebut confirmació verbal (no que no s'hagi fet)."""
    p = norm_prio(it.get("prio"))
    limit_min = PRIOS[p][1] // 60
    hh = dt.datetime.fromisoformat(it["when"]).astimezone(R.TZ).strftime("%H:%M")
    title = PRIO_TITOL[p] + " sense confirmar"
    reason = (it.get("reason_shown") or it.get("reason") or "").strip().rstrip(".")
    what = "el recordatori «%s» (programat a les %s)" % (reason, hh) if reason else "el recordatori programat a les %s" % hh
    text = ("No hem detectat confirmació que el teu familiar hagi atès %s, després de %d minuts. "
            "Comprova que estigui bé.") % (what, limit_min)
    return title, text
