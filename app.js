'use strict';
/* IAIA app (PWA) — prototype v0.1
   Two "transports" with the same interface:
   - Demo: simulated devices in the browser itself (to try the interface).
   - Mqtt: MQTT broker over secure WebSocket (wss://) -> iaia-bridge.py on the Raspberry. */

const BT_SERVICE = '6e400001-b5a3-f393-e0a9-e50e24dcca9e';   // provisional UUID (the final one must be defined)
const BT_PAIR_CHAR = '6e400002-b5a3-f393-e0a9-e50e24dcca9e';
const CODE_RE = /^IAIA-[A-Z0-9]{4}-[A-Z0-9]{4}$/;
const STALE_MS = 90000;           // no heartbeat in 90 s => inactive
const DEMO_CODE = 'IAIA-DEMO-0001';
const PRESETS = ['Hola, bon dia!', "És hora de prendre la medicació.", "Truco d'aquí a una estona."];

/* ---------- look and feel (Material You) ---------- */
const SEEDS = { verd: ['Verd', '#316a42'], blau: ['Blau', '#445e91'], lila: ['Lila', '#65558f'], rosa: ['Rosa', '#8d4a5d'], taronja: ['Taronja', '#8b4f26'], turquesa: ['Turquesa', '#006a63'] };
const SCHEMES = [['system', 'Sistema'], ['light', 'Clar'], ['dark', 'Fosc']];
const theme = Object.assign({ seed: 'verd', scheme: 'system' }, (() => { try { return JSON.parse(localStorage.getItem('iaia.theme')) || {}; } catch { return {}; } })());
if (!SEEDS[theme.seed]) theme.seed = 'verd';
if (!SCHEMES.some(x => x[0] === theme.scheme)) theme.scheme = 'system';
function applyTheme() {
  const r = document.documentElement;
  r.dataset.seed = theme.seed;
  if (theme.scheme === 'system') delete r.dataset.scheme; else r.dataset.scheme = theme.scheme;
  const c = getComputedStyle(r).getPropertyValue('--m-surface').trim();   // the browser/PWA bar takes the surface color
  const m = document.querySelector('meta[name="theme-color"]'); if (m && c) m.content = c;
}
window.matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', applyTheme);

/* ---------- utilities ---------- */
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = () => Math.random().toString(36).slice(2, 10);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  load(k, d) { try { const v = JSON.parse(localStorage.getItem('iaia.' + k)); return v ?? d; } catch { return d; } },
  save(k, v) { try { localStorage.setItem('iaia.' + k, JSON.stringify(v)); } catch { /* no storage */ } }
};
function ago(ts) {
  if (!ts) return 'mai';
  const s = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (s < 10) return 'ara mateix';
  if (s < 60) return `fa ${s} s`;
  const m = Math.round(s / 60); if (m < 60) return `fa ${m} min`;
  const h = Math.round(m / 60); if (h < 24) return `fa ${h} h`;
  return `fa ${Math.round(h / 24)} d`;
}
function hhmm(ts) { return new Date(ts).toLocaleTimeString('ca', { hour: '2-digit', minute: '2-digit' }); }
let toastT;
function hideToast() { clearTimeout(toastT); $('#toast').classList.remove('show', 'sticky'); }
// Time on screen grows with the text. Sticky notices (errors, replies) stay until the user closes them.
function toast(msg, { sticky = false } = {}) {
  const t = $('#toast'); t.textContent = msg; clearTimeout(toastT);
  t.classList.toggle('sticky', sticky); t.classList.add('show');
  if (sticky) { const b = document.createElement('button'); b.type = 'button'; b.textContent = '×'; b.setAttribute('aria-label', 'Tanca l’avís'); b.onclick = hideToast; t.appendChild(b); }
  else toastT = setTimeout(hideToast, Math.min(8000, Math.max(3000, msg.length * 70)));
}
// Dialog with focus management, Escape and backdrop close. Resolves to the chosen value, or null if dismissed.
function askDialog(title, text, buttons) {
  return new Promise(res => {
    const d = document.createElement('dialog'); d.className = 'dlg'; d.setAttribute('aria-labelledby', 'dlgt');
    d.innerHTML = `<div class="dlgin"><h3 id="dlgt">${esc(title)}</h3><p>${esc(text)}</p><div class="dlgbtns">${buttons.map(([v, label, cls]) => `<button type="button" class="btn ${cls || ''}" data-v="${esc(v)}">${esc(label)}</button>`).join('')}<button type="button" class="btn ghost" data-v="" autofocus>Enrere</button></div></div>`;
    d.addEventListener('click', e => { const b = e.target.closest('button[data-v]'); if (b) d.close(b.dataset.v); else if (e.target === d) d.close(''); });
    d.addEventListener('close', () => { d.remove(); res(d.returnValue || null); });
    document.body.appendChild(d); d.showModal();
  });
}

/* ---------- state ---------- */
const S = {
  devices: store.load('devices', []),                 // [{id, name}]
  hist: store.load('hist', {}),                       // {id: [items]} shared IAIA history (published by the Pi, retained on iaia/<id>/history)
  logs: store.load('logs', {}),                       // {id: [{mid,text,t,state,err}]}
  settings: Object.assign({ mode: '', url: '', user: '', pass: '', prefix: 'iaia', sound: true, name: '' }, store.load('settings', {})),
  vol: store.load('vol', {}),                         // {id: {pct, rev, ts}} IAIA general volume: the last value the Pi confirmed
  volp: {},                                           // {id: {target, busy}} volume change in progress (until the Pi confirms it)
  logf: {},                                           // {id: 'all'|'pend'|'conf'} Recent messages filter
  sys: store.load('sys', {}),                         // {id: Pi telemetry (temp, ram, disk, services); last known data}
  rem: store.load('rem', {}),                         // {id: {upd, items}} real reminders from the Pi (read-only)
  remq: store.load('remq', {}),                       // {id: [reminder operations pending sync]} (persistent queue on the phone)
  remfail: store.load('remfail', {}),                 // {id: [{opid, text, msg}]} operations IAIA rejected (shown until the user closes them)
  audq: store.load('audq', {}),                       // {id: [voice messages pending to send to IAIA]} (the audios are in IndexedDB)
  remui: null,                                        // open reminder form (not stored)
  draft: store.load('draft', {}),                     // {id: text typed and not yet sent}
  busy: {},                                           // {id: {ask, stage, text, stop}} the send or call in progress (one per IAIA)
  result: {},                                         // {id: {state, text, reply, err, sim}} outcome of the last call, until closed
  seen: store.load('seen', {}),                       // {id: ts} when this phone last looked at each IAIA
  since: {}, at: '', then: '', mgmt: false,           // "new" threshold per IAIA, page being looked at, pending action, "Gestió" open
  status: {},                                         // {id: {online, ts}}
  pings: {},                                          // {id: [{t, ms, ok, bus, ver, err}]} (memory only)
  conn: { kind: 'demo', msg: '' },
  add: { step: 1, method: null, code: '', name: 'IAIA', busy: false, err: '', found: '' },
  tr: null
};
const dev = id => S.devices.find(d => d.id === id);
const isOnline = id => { const s = S.status[id]; return !!(s && s.online && Date.now() - s.ts < STALE_MS); };
function setStatus(id, s) { S.status[id] = Object.assign({}, S.status[id], s); refresh(); }
function setConn(kind, msg = '') { S.conn = { kind, msg }; refresh(); }
const phoneOff = () => S.settings.mode === 'mqtt' && S.conn.kind !== 'ok';   // this phone, not the IAIA
const reachable = id => !phoneOff() && isOnline(id);
const offReason = () => phoneOff() ? 'El teu mòbil no està connectat' : 'La IAIA no està connectada';
const canHear = id => !(sysFresh(id) && S.sys[id].svc && S.sys[id].svc['ovos-listener'] === false);
const connError = m => /not authori[sz]ed|bad (user ?name|password)/i.test(m) ? 'L’usuari o la contrasenya no són correctes.' : 'No s’ha pogut connectar amb el servidor. Comprova internet i l’adreça.';
const saveDevices = () => store.save('devices', S.devices);
const saveLogs = () => store.save('logs', S.logs);
const saveDraft = (id, text) => { if (text) S.draft[id] = text; else delete S.draft[id]; store.save('draft', S.draft); };
const isDemo = () => S.settings.mode !== 'mqtt';
// Sends and calls that were in progress when the app was closed are no longer being watched.
Object.values(S.logs).forEach(l => l.forEach(e => { if (['sending', 'sent', 'delivered', 'spoken', 'listening'].includes(e.state)) e.state = 'stopped'; }));

const visible = () => S.devices.filter(d => isDemo() || d.id !== DEMO_CODE);
// The IAIA whose person page is on screen: #d-<id>, or the home itself when the family has only one
function pageId() {
  const h = hash();
  if (h.startsWith('d-')) return dev(h.slice(2)) ? h.slice(2) : '';
  return h === 'inicio' && S.settings.mode && visible().length === 1 ? visible()[0].id : '';
}
const cur = () => /^[sr]-/.test(hash()) ? hash().slice(2) : pageId();
function markSeen(id) { if (!document.hidden) { S.seen[id] = Date.now(); store.save('seen', S.seen); } }

/* ---------- what the family must not miss ---------- */
const ALERT_TTL_MS = 48 * 3600000;
// Reminders nobody confirmed. They come from the shared list and, if it is not published, from the live notice.
function alertsFor(id) {
  const now = Date.now(), today = new Date().toDateString(), items = (S.rem[id] || {}).items || [], q = (S.remq[id] || []).filter(o => o.op === 'take');
  const out = items.filter(i => i.state === 'unconfirmed' && i.prio !== 'no' && now - Date.parse(i.when) < ALERT_TTL_MS)
    .map(i => ({ rid: i.id, rev: i.rev, reason: i.reason || '', t: Date.parse(i.when), takenBy: i.taken_by || '', takenAt: Date.parse(i.taken_at) || 0, pending: q.some(o => o.rid === i.id) }));
  (S.logs[id] || []).forEach(l => {
    if (l.cat === 'reminder' && String(l.mid).startsWith('rcu-') && now - l.t < ALERT_TTL_MS && (isDemo() || !l.sim) && !items.some(i => 'rcu-' + i.id === l.mid)) out.push({ rid: '', reason: '', text: l.text, t: l.t });
  });
  return out.filter(a => !a.takenBy || new Date(a.takenAt || a.t).toDateString() === today).sort((a, b) => b.t - a.t);
}
const iso = t => new Date(t).toISOString();
const isMe = n => !!n && n === (S.settings.name || '').trim();
function alertsHtml(id) {
  return alertsFor(id).map(a => {
    const what = a.reason ? `«${esc(a.reason)}»` : a.text ? esc(a.text) : 'Recordatori';
    if (a.takenBy || a.pending) {
      const who = a.pending || isMe(a.takenBy) ? 'Te n’ocupes tu' : esc(a.takenBy) + ' se n’ocupa';
      return `<p class="alert done">✓ <b>${who}</b> · ${what}${a.pending ? ' · Pendent de sincronització' : ''}</p>`;
    }
    const msg = a.reason ? `Hola! Has pogut fer això: ${a.reason}?` : 'Hola! Com estàs?';
    return `<div class="alert"><div class="atitle">⚠ Sense confirmació · ${esc(dtCa(iso(a.t)))}</div><div>${what}</div>
      <div class="abtns">${a.rid && (S.rem[id] || {}).take ? `<button class="btn small" type="button" data-act="take" data-id="${esc(id)}" data-rid="${esc(a.rid)}">Ja me n’ocupo</button>` : ''}<button class="btn small ghost" type="button" data-act="askabout" data-id="${esc(id)}" data-text="${esc(msg.slice(0, 300))}">Truca-li</button></div></div>`;
  }).join('');
}
// What came from the IAIA side: the person's own messages and their answers to calls (newest first)
const incoming = id => timeline(id).filter(m => m.state === 'incoming' || (m.aud && m.aud.dir === 'out') || m.reply);
const whenTxt = t => new Date(t).toDateString() === new Date().toDateString() ? hhmm(t) : new Date(t).toLocaleDateString('ca', { day: 'numeric', month: 'short' }) + ' ' + hhmm(t);
const saidTxt = m => m.reply ? `«${esc(m.reply)}»` : m.aud ? '🎤 Missatge de veu' : `«${esc(m.text)}»`;
function latestHtml(id) {
  const m = incoming(id)[0]; if (!m) return '';
  const isNew = m.t > (S.since[id] ?? Infinity);
  return `<div class="latest"><div class="lhead">Últim missatge · ${esc(whenTxt(m.t))}${isNew ? ' <span class="bdg new">Nou</span>' : ''}</div><div class="ltext">${saidTxt(m)}</div>${m.sim ? '<div class="t">Inventat (demostració)</div>' : ''}${m.aud ? vpHtml(m.mid, m.aud.dur) : ''}</div>`;
}
// The call takes the place of the buttons: progress while it lasts, then the answer until it is closed
function callHtml(id) {
  const job = S.busy[id], r = S.result[id], b = (act, label, cls) => `<button class="btn ${cls || ''}" type="button" data-act="${act}">${label}</button>`;
  if (job) {
    const at = { sending: 0, sent: 1, delivered: 1, spoken: 2, said: 2, listening: 2 }[job.stage] || 0;
    const steps = job.ask ? ['Enviat', 'Dit', 'Escoltant', 'Ha respost'] : ['Enviat', 'Dit'];
    return `<div class="callbox"><div class="ctitle">${job.ask ? 'Trucant' : 'Enviant'}: «${esc(job.text)}»</div><ol class="stages">${steps.map((t, i) => `<li class="${i < at ? 'done' : i === at ? 'now' : ''}"${i === at ? ' aria-current="step"' : ''}>${t}</li>`).join('')}</ol>${b('stopwait', 'Deixa d’esperar', 'small ghost')}</div>`;
  }
  if (!r) return '';
  if (r.state === 'replied') return `<div class="callbox"><div class="ctitle">Ha respost</div><div class="cbig">«${esc(r.reply)}»</div>${r.sim ? '<div class="t">Resposta inventada (demostració)</div>' : ''}<div class="abtns">${b('answer', 'Respon')}${b('closeresult', 'Tanca', 'ghost')}</div></div>`;
  const title = r.state === 'noreply' ? 'No ha contestat' : 'No s’ha pogut fer';
  return `<div class="callbox${r.state === 'failed' ? ' err' : ''}"><div class="ctitle">${title}</div>${r.err ? `<div>${esc(r.err)}</div>` : ''}<div class="abtns">${b('recall', 'Torna-ho a provar')}${b('govoice', 'Envia la teva veu', 'ghost')}${b('closeresult', 'Tanca', 'ghost')}</div></div>`;
}
const setHtml = (sel, h) => { const el = $(sel); if (el && el.dataset.h !== h) { el.dataset.h = h; el.innerHTML = h; } };   // repaint only on change: focus stays

/* ---------- DEMO transport ---------- */
function demoSpeak(text) {
  if (!S.settings.sound || !('speechSynthesis' in window)) return;
  try {
    const u = new SpeechSynthesisUtterance(text); u.lang = 'ca-ES'; u.rate = .9;
    const v = speechSynthesis.getVoices().find(v => /^ca/i.test(v.lang)); if (v) u.voice = v;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  } catch { /* no voice */ }
}
class Demo {
  constructor() { this.sim = store.load('sim', {}); this.t = null; }
  isOn(id) { return this.sim[id] !== false; }
  start() { this.stop(); this.push(); this.t = setInterval(() => this.push(), 5000); setConn('demo'); }
  stop() { clearInterval(this.t); }
  push() { S.devices.forEach(d => { const on = this.isOn(d.id); setStatus(d.id, on ? { online: true, ts: Date.now() } : { online: false }); }); }
  setPower(id, on) { this.sim[id] = on; store.save('sim', this.sim); this.push(); }
  watch() { this.push(); }
  unwatch() { }
  async pair(code) {
    await sleep(700);
    if (!CODE_RE.test(code)) throw new Error('El codi no és vàlid. Té el format IAIA-XXXX-XXXX.');
    return { id: code };
  }
  async ping(id) {
    const t0 = performance.now();
    if (!this.isOn(id)) { await sleep(3000); throw new Error('La IAIA simulada està apagada.'); }
    await sleep(120 + Math.random() * 300);
    return { ms: Math.round(performance.now() - t0), bus: true, ver: 'demo' };
  }
  async ask(id, text, cb) {   // simulated call: says, listens and the person "answers"
    if (!this.isOn(id)) throw new Error('La IAIA no està connectada.');
    cb('sent'); await sleep(350);
    cb('delivered'); await sleep(900 + text.length * 35);
    cb('spoken'); demoSpeak(text); await sleep(600);
    cb('listening'); await sleep(2200);
    if (!this.isOn(id)) throw new Error('La IAIA s’ha desconnectat mentre escoltava.');
    return { text: 'Sí, estic bé, gràcies. I tu?' };
  }
  async send(id, text, cb) {
    if (!this.isOn(id)) throw new Error('La IAIA no està connectada.');
    cb('sent'); await sleep(350);
    cb('delivered'); await sleep(900 + text.length * 35);
    if (!this.isOn(id)) throw new Error('La IAIA s’ha desconnectat abans de parlar.');
    cb('said'); demoSpeak(text);
  }
  async audSend(id, e, blob, onProg) { if (!this.isOn(id)) throw new Error('offline'); onProg && onProg([1, 1]); await sleep(600); return { ok: true, state: 'received' }; }
  async remSend(id, op) {
    if (!this.isOn(id) || op.op !== 'take') throw new Error('offline');   // the other reminder operations are not simulated
    await sleep(300);
    const it = ((S.rem[id] || {}).items || []).find(i => i.id === op.rid);
    if (it) { it.taken_by = S.settings.name; it.taken_at = new Date().toISOString(); store.save('rem', S.rem); }
    return { ok: true };
  }
  async volSend(id, op) {
    if (!this.isOn(id)) throw new Error('offline');
    await sleep(250);
    const cur = (S.vol[id] || { pct: 50, rev: 0 }).pct, pct = op.op === 'reset' ? 50 : op.op === 'delta' ? Math.max(0, Math.min(100, cur + op.delta)) : Math.max(0, Math.min(100, op.pct));
    S.vol[id] = { pct, rev: ((S.vol[id] || {}).rev || 0) + 1, ts: Date.now() };
    return { ok: true, pct, rev: S.vol[id].rev };
  }
  async audGet(id, aid) { const b = await audBlob.get('cache', aid); if (!b) throw new Error('Aquest àudio ja no està disponible.'); return b; }
}

/* ---------- MQTT transport (real) ---------- */
function loadMqttLib() {
  if (window.mqtt) return Promise.resolve();
  return new Promise((ok, ko) => {
    const s = document.createElement('script');
    s.src = 'https://cdn.jsdelivr.net/npm/mqtt@5/dist/mqtt.min.js';
    s.onload = ok; s.onerror = () => ko(new Error('No es va poder carregar la llibreria MQTT.'));
    document.head.appendChild(s);
  });
}
class Mqtt {
  constructor() { this.c = null; this.pending = new Map(); this.seenWait = new Map(); this.connected = false; }
  get p() { return S.settings.prefix || 'iaia'; }
  async start() {
    this.stop(); this.lastErr = ''; setConn('off', 'Connectant…');
    const s = S.settings;
    const okUrl = /^wss:\/\//i.test(s.url) || (/^ws:\/\//i.test(s.url) && location.protocol === 'http:');
    if (!okUrl) { setConn('err', location.protocol === 'http:' ? 'Falta l’adreça del servidor. Escriu-la a Configuració (comença per ws:// o wss://).' : 'Falta l’adreça del servidor. Escriu-la a Configuració (comença per wss://).'); return; }
    try { await loadMqttLib(); } catch (e) { setConn('err', e.message); return; }
    this.c = window.mqtt.connect(s.url, { username: s.user || undefined, password: s.pass || undefined,
      clientId: 'iaia-pwa-' + uid(), reconnectPeriod: 3000, connectTimeout: 8000, clean: true });
    this.c.on('connect', () => { this.connected = true; this.lastErr = ''; setConn('ok'); S.devices.forEach(d => this.watch(d.id)); setTimeout(() => { remFlushAll(); audFlushAll(); }, 1500); });
    this.c.on('close', () => { this.connected = false; setConn(this.lastErr ? 'err' : 'off', this.lastErr || 'S’ha perdut la connexió amb el servidor.'); });
    this.c.on('error', e => { this.lastErr = connError(e.message || ''); setConn('err', this.lastErr); });
    this.c.on('message', (topic, payload) => this.onMsg(topic, payload));
  }
  stop() { if (this.c) { try { this.c.end(true); } catch { } this.c = null; } this.connected = false; }
  watch(id) { if (this.c && this.connected) this.c.subscribe([`${this.p}/${id}/status`, `${this.p}/${id}/ack`, `${this.p}/${id}/messages`, `${this.p}/${id}/history`], { qos: 1 }); }
  unwatch(id) { if (this.c) this.c.unsubscribe([`${this.p}/${id}/status`, `${this.p}/${id}/ack`, `${this.p}/${id}/messages`, `${this.p}/${id}/history`]); }
  onMsg(topic, payload) {
    let j; try { j = JSON.parse(payload.toString()); } catch { return; }
    const [, id, kind] = topic.split('/');
    if (kind === 'status') {
      if (this.seenWait.has(id)) this.seenWait.get(id)();
      const o = { online: !!j.online, ts: j.ts ? j.ts * 1000 : Date.now() };
      if (j.sys && typeof j.sys === 'object') { S.sys[id] = j.sys; store.save('sys', S.sys); }   // the Last Will "offline" carries no data: the last ones are kept
      if (j.vol && typeof j.vol.pct === 'number') { S.vol[id] = { pct: j.vol.pct, rev: j.vol.rev || 0, ts: o.ts }; store.save('vol', S.vol); const vp = S.volp[id]; if (vp && !vp.busy && !vp.drag) delete S.volp[id]; }
      setStatus(id, o);
      if (o.online) { remFlush(id); audFlush(id); }
    }
    if (kind === 'ack' && this.pending.has(j.id)) this.pending.get(j.id)(j);
    if (kind === 'history' && Array.isArray(j.items)) {        // shared history (retained): all family members with this IAIA see it
      const prevIds = new Set((S.hist[id] || []).map(i => i.id)), had = (S.hist[id] || []).length > 0;
      S.hist[id] = j.items.filter(i => i && i.id && typeof i.text === 'string');
      store.save('hist', S.hist);
      if (had && S.hist[id].some(i => i.kind === 'audio' && i.dir === 'out' && !prevIds.has(i.id))) toast('🎤 Nou missatge de veu de la IAIA');
      audGC();
      if (j.sys && j.sys.ts && (!S.sys[id] || j.sys.ts > (S.sys[id].ts || 0))) { S.sys[id] = j.sys; store.save('sys', S.sys); }
      if (j.reminders && Array.isArray(j.reminders.items)) { S.rem[id] = j.reminders; store.save('rem', S.rem); }
      refresh();
    }
    if (kind === 'messages' && j.id && typeof j.text === 'string' && j.text.trim()) {   // message the elderly person sends on their own initiative
      // receipt confirmation: IAIA only considers the message delivered when the app confirms it (always sent, even if it is a duplicate)
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: j.id, type: 'msg_ack', ts: Math.floor(Date.now() / 1000) }), { qos: 1 });
      const logs = S.logs[id] || [];
      if (logs.some(e => e.mid === j.id)) return;                                        // already shown (QoS 1 redelivery)
      const cat = AVIS[j.category] ? j.category : '';       // automatic notice (issue #9): timer, reminder or system alert
      addLog(id, { mid: j.id, text: j.text, t: j.ts ? j.ts * 1000 : Date.now(), state: cat ? 'alert' : 'incoming', source: j.source || '', cat });
      toast(cat ? AVIS[cat][0] + ' ' + (j.title ? j.title + ': ' : '') + j.text.slice(0, 80) : 'Missatge de la IAIA: ' + j.text.slice(0, 80));
      refresh();
    }
  }
  remSend(id, op) {   // sends a reminder operation and waits for IAIA's confirmation (ack stage "rem")
    if (!this.connected) return Promise.reject(new Error('offline'));
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(op.id); rej(new Error('timeout')); }, 12000);
      this.pending.set(op.id, j => { if (j.stage !== 'rem') return; clearTimeout(to); this.pending.delete(op.id); res(j); });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify(Object.assign({}, op, { type: 'rem', ts: Math.floor(Date.now() / 1000), from: S.settings.name || '' })), { qos: 1 });
    });
  }
  volSend(id, op) {   // general volume command; it is only considered applied when the Pi confirms it (ack stage "vol")
    if (!this.connected) return Promise.reject(new Error('offline'));
    const oid = 'v' + uid();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(oid); rej(new Error('timeout')); }, 8000);
      this.pending.set(oid, j => { if (j.stage !== 'vol') return; clearTimeout(to); this.pending.delete(oid); j.ok ? res(j) : rej(new Error(j.msg || 'No s’ha pogut canviar el volum.')); });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify(Object.assign({}, op, { id: oid, type: 'vol', ts: Math.floor(Date.now() / 1000), from: S.settings.name || '' })), { qos: 1 });
    });
  }
  audWait(aid, ms) {   // waits for the final ack of an audio upload (null if it does not arrive)
    return new Promise(res => {
      const to = setTimeout(() => { this.pending.delete(aid); res(null); }, ms);
      this.pending.set(aid, j => { if (j.stage !== 'audio') return; clearTimeout(to); this.pending.delete(aid); res(j); });
    });
  }
  async audSend(id, e, blob, onProg) {   // uploads the audio in chunks (cmd) and waits for IAIA to acknowledge it; safe resends (IAIA ignores duplicates)
    if (!this.connected) throw new Error('offline');
    const buf = new Uint8Array(await blob.arrayBuffer()), sha = await sha256hex(buf), n = Math.max(1, Math.ceil(buf.length / AUD_CHUNK));
    const all = [...Array(n).keys()];
    const pub = i => new Promise((ok, ko) => this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ type: 'audio', id: e.id, i, n, size: buf.length, sha, mime: e.mime, dur: e.dur, from: e.from || '', ts: Math.floor(Date.now() / 1000), data: b64(buf.subarray(i * AUD_CHUNK, (i + 1) * AUD_CHUNK)) }), { qos: 1 }, err => err ? ko(err) : ok()));
    let todo = all;
    for (let round = 0; round < 4; round++) {
      const ackP = this.audWait(e.id, 25000);
      try { for (const i of todo) { await pub(i); onProg && onProg([i + 1, n]); } } catch (err) { this.pending.delete(e.id); throw err; }
      let a = await ackP;
      if (!a) {   // no ack: ask what is missing
        const q = this.audWait(e.id, 8000);
        this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ type: 'audio', op: 'status', id: e.id }), { qos: 1 });
        a = await q;
      }
      if (a && a.ok) return a;
      if (a && a.error === 'incomplet' && Array.isArray(a.missing)) { todo = a.missing; continue; }
      if (!a || a.error === 'desconegut') { todo = all; continue; }
      const er = new Error(a.msg || 'La IAIA no ha pogut rebre l’àudio.'); er.perm = a.error !== 'busy'; throw er;
    }
    throw new Error('La IAIA no ha confirmat la recepció.');
  }
  audGet(id, aid) {   // requests an audio from the history (IAIA serves it in chunks on the ack topic) and returns it as a verified Blob
    if (!this.connected) return Promise.reject(new Error('El teu mòbil no està connectat.'));
    return new Promise((res, rej) => {
      const rid = 'g' + uid() + uid(), got = new Map(); let n = 0, sha = '', mime = 'audio/mp4', tries = 0, to, done = false;
      const end = (fn, v) => { if (done) return; done = true; clearTimeout(to); this.pending.delete(rid); fn(v); };
      const ask = need => this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ type: 'audio_get', id: rid, aid, need, ts: Math.floor(Date.now() / 1000) }), { qos: 1 });
      const arm = () => { clearTimeout(to); to = setTimeout(() => { if (++tries > 3) return end(rej, new Error('L’àudio no ha arribat. Torna-ho a provar.')); ask(n ? [...Array(n).keys()].filter(i => !got.has(i)) : undefined); arm(); }, 8000); };
      this.pending.set(rid, async j => {
        if (done || j.stage !== 'audio_data') return;
        if (j.ok === false) return end(rej, Object.assign(new Error(j.msg || 'Aquest àudio ja no està disponible.'), { code: j.error }));
        got.set(j.i, j.data); n = j.n; sha = j.sha || ''; mime = j.mime || mime; arm();
        if (got.size < n) return;
        const parts = [...Array(n).keys()].map(i => unb64(got.get(i))), blob = new Blob(parts, { type: mime });
        if (sha && window.crypto && crypto.subtle && (await sha256hex(new Uint8Array(await blob.arrayBuffer()))) !== sha) return end(rej, new Error('L’àudio ha arribat malmès. Torna-ho a provar.'));
        end(res, blob);
      });
      ask(); arm();
    });
  }
  async pair(code) {
    if (!CODE_RE.test(code)) throw new Error('El codi no és vàlid. Té el format IAIA-XXXX-XXXX.');
    if (!this.connected) throw new Error('El teu mòbil no està connectat. Revisa la connexió a Configuració.');
    const topic = `${this.p}/${code}/status`;
    const seen = await new Promise(res => {   // the status is retained: a real IAIA answers at once
      const end = v => { clearTimeout(to); this.seenWait.delete(code); res(v); };
      const to = setTimeout(() => end(false), 5000);
      this.seenWait.set(code, () => end(true));
      this.c.subscribe(topic, { qos: 1 });
    });
    if (!dev(code) && this.c) this.c.unsubscribe(topic);
    return { id: code, seen };   // v0.1: the code is the identifier. In production: exchange it in the cloud for own credentials.
  }
  ask(id, text, cb, mid0) {   // call: IAIA says the text, listens for an answer and returns it
    if (!this.connected) return Promise.reject(new Error('El teu mòbil no està connectat.'));
    if (!isOnline(id)) return Promise.reject(new Error('La IAIA no està connectada.'));
    const mid = mid0 || uid();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('La trucada no ha acabat a temps.')); }, 150000);
      this.pending.set(mid, j => {
        if (j.stage === 'received') return cb('delivered');
        if (j.stage === 'said') return cb('spoken');
        if (j.stage === 'listening') return cb('listening');
        if (j.stage !== 'reply') return;
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok) res({ text: String(j.text || '') }); else rej(new Error(j.error || 'La IAIA no ho ha pogut fer.'));
      });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: mid, type: 'ask', text, from: S.settings.name || undefined, ts: Math.floor(Date.now() / 1000) }),
        { qos: 1 }, err => { if (err) { clearTimeout(to); this.pending.delete(mid); rej(err); } else cb('sent'); });
    });
  }
  ping(id) {   // ping/pong: IAIA answers instantly, without speaking. It does not require it to be shown as active.
    if (!this.connected) return Promise.reject(new Error('El teu mòbil no està connectat.'));
    const mid = uid(), t0 = performance.now();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('Sense resposta en 8 segons.')); }, 8000);
      this.pending.set(mid, j => {
        if (j.stage !== 'pong') return;
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok === false) rej(new Error(j.error || 'La IAIA no ho ha pogut fer.'));
        else res({ ms: Math.round(performance.now() - t0), bus: j.bus !== false, ver: j.ver || '' });
      });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: mid, type: 'ping', ts: Math.floor(Date.now() / 1000) }),
        { qos: 1 }, err => { if (err) { clearTimeout(to); this.pending.delete(mid); rej(err); } });
    });
  }
  send(id, text, cb, mid0) {
    if (!this.connected) return Promise.reject(new Error('El teu mòbil no està connectat.'));
    if (!isOnline(id)) return Promise.reject(new Error('La IAIA no està connectada.'));
    const mid = mid0 || uid();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('La IAIA no ha confirmat a temps.')); }, 45000);
      this.pending.set(mid, j => {
        if (j.stage === 'received') return cb('delivered');
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok) { cb('said'); res(); } else rej(new Error(j.error || 'La IAIA no ho ha pogut fer.'));
      });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: mid, type: 'say', text, from: S.settings.name || undefined, ts: Math.floor(Date.now() / 1000) }),
        { qos: 1 }, err => { if (err) { clearTimeout(to); rej(err); } else cb('sent'); });
    });
  }
}

function useTransport() {
  if (S.tr) S.tr.stop();
  S.tr = S.settings.mode === 'mqtt' ? new Mqtt() : new Demo();
  S.status = {};
  S.tr.start();
}

/* ---------- Bluetooth ---------- */
const btSupported = () => !!navigator.bluetooth;
async function scanBT() {
  if (S.settings.mode === 'demo') { await sleep(2000); return { name: 'IAIA-DEMO', code: 'IAIA-DEMO-0001' }; }
  if (!btSupported()) throw new Error('Aquest navegador no permet Bluetooth web. Fes servir el codi de l’etiqueta.');
  const d = await navigator.bluetooth.requestDevice({ filters: [{ namePrefix: 'IAIA-' }], optionalServices: [BT_SERVICE] });
  try {
    const g = await d.gatt.connect(); const srv = await g.getPrimaryService(BT_SERVICE);
    const v = await (await srv.getCharacteristic(BT_PAIR_CHAR)).readValue();
    g.disconnect(); return { name: d.name, code: new TextDecoder().decode(v).trim().toUpperCase() };
  } catch { return { name: d.name, code: '' }; }
}

/* ---------- views ---------- */
const ICONS = {
  home: '<svg viewBox="0 0 24 24"><path d="M3 11l9-8 9 8M5 10v10h14V10"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/></svg>',
  gear: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z"/></svg>'
};
function tabbar(h) {
  const t = (href, key, label, on) => `<a href="#${href}" class="${on ? 'act' : ''}"${on ? ' aria-current="page"' : ''}><span class="ind">${ICONS[key]}</span><span>${label}</span></a>`;
  return `<nav class="tabbar">${t('inicio', 'home', 'Inici', !['nuevo', 'ajustes'].includes(h))}${t('nuevo', 'plus', 'Afegeix', h === 'nuevo')}${t('ajustes', 'gear', 'Configuració', h === 'ajustes')}</nav>`;
}
function connBadge() {
  const { kind } = S.conn;
  if (kind === 'demo') return '<span class="badge demo">Demostració</span>';
  if (kind === 'ok') return '<span class="badge ok">Connectat</span>';
  return `<span class="badge ${kind}">${kind === 'err' ? 'Mòbil sense connexió' : 'Sense connexió'}</span>`;
}
function connHtml() {
  if (!phoneOff()) return '';
  if (S.conn.msg === 'Connectant…') return '<div class="note">Connectant amb el servidor…</div>';
  return `<div class="stale"><b>El teu mòbil no està connectat.</b> ${esc(S.conn.msg)} Ara no podem saber com està la IAIA.<div class="staleact"><button class="btn small ghost" type="button" data-act="reconnect">Torna-ho a provar</button><a href="#ajustes">Revisa la connexió</a></div></div>`;
}
function syncConn() {
  const el = $('#connbar'); if (!el) return;
  const h = connHtml(); if (el.dataset.h === h) return;
  el.dataset.h = h; el.innerHTML = h;
}
function devState(id) {
  if (phoneOff()) return ['off', 'Sense dades'];
  if (!isOnline(id)) return ['off', 'Inactiva'];
  return canHear(id) ? ['on', 'Activa'] : ['deaf', 'No pot escoltar'];
}
const pillHtml = id => { const [cls, label] = devState(id); return `<span class="pill ${cls}"><i class="dot"></i>${label}</span>`; };
const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
const standalone = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone;
let deferredInstall = null;
window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); deferredInstall = e; refresh(); });
function installBanner() {
  if (standalone() || store.load('hideInstall', false)) return '';
  if (isIOS) return `<div class="install"><span>📲 Per instal·lar-la: prem <b>Comparteix</b> i després <b>«Afegeix a la pantalla d’inici»</b>.</span><button data-act="hideinstall" aria-label="Tanca">×</button></div>`;
  if (deferredInstall) return `<div class="install"><span>📲 Instal·la l’app al mòbil.</span><button class="btn small" style="margin-left:auto" data-act="install">Instal·la</button><button data-act="hideinstall" style="margin-left:0" aria-label="Tanca">×</button></div>`;
  return '';
}

function vHome() {
  const list = visible(), one = list.length === 1;
  if (one) return vDev(list[0]);
  const on = list.filter(d => reachable(d.id)).length;
  const cards = list.map(d => {
    const id = esc(d.id), m = incoming(d.id)[0];
    if (S.seen[d.id] === undefined) markSeen(d.id);
    return `<div class="card person"><a class="phead" href="#d-${id}"><span class="name">${esc(d.name)}</span>${pillHtml(d.id)}</a>${alertsHtml(d.id)}
      ${m ? `<a class="plast" href="#d-${id}">${m.t > (S.seen[d.id] || Infinity) ? '<span class="bdg new">Nou</span> ' : ''}${saidTxt(m)} <span class="t">· ${esc(whenTxt(m.t))}</span></a>` : ''}
      <div class="abtns"><button class="btn small" type="button" data-act="gocall" data-id="${id}">📞 Truca</button><button class="btn small ghost" type="button" data-act="govoice" data-id="${id}">🎤 Envia la teva veu</button></div></div>`;
  }).join('');
  const empty = `<div class="empty"><div class="big">🔌</div><h2 style="margin:6px 0">Encara no tens cap IAIA</h2>
    <p>Endolla la IAIA i afegeix-la amb el codi de la seva etiqueta o per Bluetooth.</p>
    <a class="btn" href="#nuevo">Afegeix la meva primera IAIA</a></div>`;
  return `<header class="top"><div><h1>IAIA</h1><p class="sub">${!list.length ? 'A prop dels teus' : phoneOff() ? `${list.length} IAIA` : `${on} de ${list.length} actives`}</p></div>${connBadge()}</header>
    ${installBanner()}${list.length ? cards : empty}`;
}

function vWelcome() {
  return `<header class="top"><div><h1>IAIA</h1><p class="sub">Com vols començar?</p></div></header>
    <button class="opt" data-act="choose" data-m="mqtt"><span class="ico">🏠</span><div><b>Connecta una IAIA real</b><span>Per parlar amb la persona gran. Cal l’adreça del servidor, l’usuari i la contrasenya.</span></div></button>
    <button class="opt" data-act="choose" data-m="demo"><span class="ico">🧪</span><div><b>Prova la demostració</b><span>Tot és simulat: no s’envia res a cap IAIA i les respostes són inventades.</span></div></button>
    <p class="hint">Ho pots canviar quan vulguis a Configuració.</p>`;
}
const demoBar = () => isDemo() ? '<div class="demobar"><b>Demostració:</b> res no arriba a cap IAIA i les respostes són inventades.</div>' : '';

function stateLabel(st) {
  return { sending: ['Enviant…', 'wait'], sent: ['Enviat', 'wait'], delivered: ['Rebut', 'wait'], said: ['✓ Dit', 'ok'], stopped: ['Has deixat d’esperar', 'wait'], spoken: ['Dit', 'wait'], listening: ['👂 Escoltant…', 'wait'], replied: ['💬 Ha respost', 'ok'], incoming: ['💌 De la IAIA', 'ok'], alert: ['', ''], noreply: ['Sense resposta', 'fail'], failed: ['✗ Ha fallat', 'fail'], a_pending: ['Pendent d’enviar', 'wait'], a_sending: ['Enviant…', 'wait'], a_received: ['Rebut per la IAIA', 'wait'], a_played: ['✓ Reproduït', 'ok'], a_pendconf: ['Reproduït · pendent de confirmació', 'wait'], a_confirmed: ['✓ Confirmat: l’ha escoltat', 'ok'], a_sent: ['Enviat a la família', 'ok'], a_failed: ['✗ Ha fallat', 'fail'] }[st] || ['', ''];
}
const AVIS = { timer: ['⏰', 'Temporitzador'], reminder: ['📅', 'Recordatori'], system: ['⚠️', 'Alerta del sistema'] };   // automatic notices from IAIA
const HIST_TTL_MS = 7 * 86400000, HIST_MAX = 30;   // last 30 messages, 7-day expiry
function histState(h) {
  if (h.kind === 'voluntary') return 'incoming';
  if (h.kind === 'alert') return 'alert';
  if (h.kind === 'call') return { replied: 'replied', noreply: 'noreply', failed: 'failed' }[h.state] || 'delivered';
  return { said: 'said', failed: 'failed' }[h.state] || 'delivered';
}
// Group history of this IAIA: what the Pi publishes + what this phone has in progress (joined by id)
function timeline(id) {
  const now = Date.now(), by = new Map(), FINAL = ['replied', 'noreply', 'failed', 'said', 'incoming', 'alert'];
  (S.hist[id] || []).forEach(h => h.kind === 'audio' ? by.set(h.id, { mid: h.id, text: 'Missatge de veu', t: (h.t || 0) * 1000, state: audState(h), aud: { dir: h.dir === 'out' ? 'out' : 'in', dur: h.dur || 0, conf: h.conf || '', tp: h.tp || 0, tc: h.tc || 0 }, from: h.from || '', err: h.err || '', source: '', cat: '' }) : by.set(h.id, { mid: h.id, text: h.text, t: (h.t || 0) * 1000, state: histState(h), ask: h.kind === 'call', reply: h.reply, err: h.err, source: h.source || '', from: h.from || '', cat: h.category || '' }));
  (S.logs[id] || []).forEach(l => { const o = by.get(l.mid); if (!o) by.set(l.mid, l); else if (!l.aud && l.state !== 'stopped' && !FINAL.includes(l.state)) o.state = l.state; if (o && l.sim) o.sim = true; });
  return [...by.values()].filter(e => (isDemo() || !e.sim) && e.cat !== 'system' && e.cat !== 'reminder' && now - e.t < HIST_TTL_MS).sort((a, b) => b.t - a.t).slice(0, HIST_MAX);
}
function whoHtml(m) {
  if (m.source === 'iaia_voluntary' || m.source === 'iaia_alert') return '';
  const n = (m.from || '').trim();
  return (m.sim ? 'Simulat · ' : '') + (n ? '👤 ' + esc(n === (S.settings.name || '').trim() ? 'Tu' : n) + ' · ' : '');
}
const pendAud = id => timeline(id).filter(m => m.aud && m.aud.conf === 'pending' && m.state !== 'a_confirmed').length;
function filtHtml(id) {
  const f = S.logf[id] || 'all', n = pendAud(id), chip = (k, t) => `<button class="chip ${f === k ? 'on' : ''}" type="button" data-act="logf" data-f="${k}" aria-pressed="${f === k}">${t}</button>`;
  return `<div class="chips" style="margin:0 0 6px">${chip('all', 'Tots')}${chip('pend', 'Pendents de confirmació' + (n ? ' (' + n + ')' : ''))}${chip('conf', 'Confirmats')}</div>${n ? `<p class="hint" style="margin:0 0 6px">🎤 ${n} ${n === 1 ? 'missatge de veu pendent' : 'missatges de veu pendents'} de confirmació per la persona gran.</p>` : ''}`;
}
function logHtml(id) {
  let l = timeline(id);
  const f = S.logf[id] || 'all';
  if (f === 'pend') l = l.filter(m => m.aud && m.state === 'a_pendconf' || m.aud && m.aud.conf === 'pending' && m.state !== 'a_confirmed');
  if (f === 'conf') l = l.filter(m => m.state === 'a_confirmed');
  if (!l.length && f !== 'all') return '<p class="hint">No hi ha cap missatge en aquest filtre.</p>';
  if (!l.length) return '<p class="hint">Encara no hi ha missatges de la família amb aquesta IAIA.</p>';
  return `<ul class="log">${l.map(m => { const [lab, cls] = stateLabel(m.state);
    const av = AVIS[m.cat];
    if (m.aud) return audItemHtml(m, id, lab, cls);
    return `<li${av ? ` class="avis avis-${m.cat}"` : ''}><div>${m.source === 'iaia_voluntary' ? '<div class="t">Missatge enviat voluntàriament des d\'IAIA</div>' : ''}${av ? `<div class="t av">${av[0]} ${av[1]}</div>` : ''}<div>${m.ask ? '📞 ' : ''}${esc(m.text)}</div><div class="t">${whoHtml(m)}${hhmm(m.t)}${m.err ? ' · ' + esc(m.err) : ''}</div>${m.reply ? `<div class="reply">${m.sim ? '<b>Resposta inventada:</b> ' : ''}${esc(m.reply)}</div>` : ''}</div><span class="st ${cls}">${lab}</span></li>`; }).join('')}</ul>`;
}
function pingHtml(id) {
  const l = (S.pings[id] || []).slice(0, 5);
  if (!l.length) return '';
  return `<ul class="log" style="margin-top:10px">${l.map(r => r.wait
    ? `<li><div><div>Esperant resposta…</div><div class="t">${hhmm(r.t)}</div></div><span class="st wait">…</span></li>`
    : r.ok
      ? `<li><div><div>${r.bus ? `Ha contestat en ${(r.ms / 1000).toFixed(1).replace('.', ',')} s` : 'Contesta, però l’assistent de veu no funciona'}</div><div class="t">${hhmm(r.t)}</div></div><span class="st ${r.bus ? 'ok' : 'fail'}">${r.bus ? '✓ Respon' : '! Sense veu'}</span></li>`
      : `<li><div><div>No ha contestat</div><div class="t">${hhmm(r.t)} · ${esc(r.err)}</div></div><span class="st fail">✗ Sense resposta</span></li>`).join('')}</ul>`;
}
function statusHtml(d) { return pillHtml(d.id); }
function statusLine(d) {
  const o = reachable(d.id), st = S.status[d.id];
  return phoneOff() ? '' : !o ? 'Vist ' + ago(st && st.ts) : canHear(d.id) ? 'Senyal ' + ago(st.ts) : 'Ara no rebràs respostes';
}
function mgmtTitle(id) {
  const L = sysLevels(S.sys[id]), bad = L ? Object.keys(L).filter(k => L[k] !== 'ok') : [];
  return 'Gestió' + (bad.length ? ` <span class="lv-${worst(Object.values(L))} mwarn">⚠ ${esc(causeOf(bad[0]))}</span>` : '');
}
function vDev(d) {
  const many = visible().length > 1;
  if (S.seen[d.id] === undefined) markSeen(d.id);
  return `${many ? '<a class="back" href="#inicio">‹ Les meves IAIA</a>' : ''}
    <header class="top"><div><h1 id="dname">${esc(d.name)}</h1><p class="sub" id="dline">${statusLine(d)}</p></div><div id="dst">${statusHtml(d)}</div></header>
    ${hash() === 'inicio' ? installBanner() : ''}
    <div class="devgrid"><div class="col">
    <div id="alerts">${alertsHtml(d.id)}</div>
    <div id="latest">${latestHtml(d.id)}</div>
    <div class="panel compose"><div class="row"><label for="msg" style="margin:0 0 0 4px">Què li vols dir?</label>
        <button class="mic" id="mic" data-act="vtoggle" type="button" aria-label="Dicta el missatge amb la veu"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>Dicta</button></div>
      <div class="msgbox"><textarea id="msg" maxlength="300" rows="2" placeholder="Escriu el missatge…">${esc(S.draft[d.id] || '')}</textarea></div>
      <div class="vbar" id="vbar" hidden aria-live="polite"></div>
      <div id="callbtns">
        <button class="btn block" id="call" data-act="call" disabled>📞 Truca i escolta</button>
        <button class="btn block ghost" id="vmic" data-act="vmtoggle" type="button">🎤 Envia la teva veu</button>
        <button class="btn block text" id="send" data-act="send" disabled>🔊 Només que ho digui</button>
      </div>
      <div class="vbar" id="vmbar" hidden aria-live="polite"></div>
      <div id="callbar" aria-live="polite"></div>
      <p class="hint" id="sendhint"></p>
      <div class="chips">${PRESETS.map(p => `<button class="chip" data-act="preset" data-t="${esc(p)}">${esc(p)}</button>`).join('')}</div>
      <div class="row"><span class="hint" style="margin:0">Ho dirà en veu alta, tal com ho escriguis.</span><span class="count" id="cnt">${(S.draft[d.id] || '').length}/300</span></div></div>
    </div><div class="col">
    <h2 style="margin-top:0">Missatges</h2><div id="logfilt">${filtHtml(d.id)}</div><p class="hint" style="margin:0 0 6px">Els veu tota la família (últims 30, 7 dies).</p><div class="panel" id="log">${logHtml(d.id)}</div>
    <div class="tiles" id="remtile">${remTile(d.id)}</div>
    <details class="mgmt" id="mgmt" ${S.mgmt ? 'open' : ''}><summary id="mgmtsum">${mgmtTitle(d.id)}</summary>
      <div class="tiles" id="systile">${sysTile(d.id)}</div>
      <div class="panel"><div class="row"><div><div style="font-weight:600">Comprova que la IAIA respon</div><div class="hint" style="margin:2px 0 0">Li enviem un senyal i mirem si contesta. No diu res en veu alta.</div></div>
        <button class="btn small ghost" id="ping" data-act="ping">Comprova-ho</button></div>
        <div id="pingres">${pingHtml(d.id)}</div></div>
      <h2>Volum d’IAIA</h2><div class="panel" id="volpanel">${volHtml(d.id)}</div>
      <h2>Aquesta IAIA</h2><div class="panel">
        <label for="rn" style="margin-top:0">Nom</label>
        <div class="row"><input type="text" id="rn" value="${esc(d.name)}" maxlength="30"><button class="btn small ghost" data-act="rename">Desa</button></div>
        <p class="hint">Codi: ${esc(d.id)}</p>
        <p class="hint">${S.settings.name ? 'Enviaràs com a <b>' + esc(S.settings.name) + '</b>.' : 'Posa el teu nom a <a href="#ajustes">Configuració</a> perquè la teva família sàpiga qui escriu.'}</p>
        <div style="margin-top:14px"><button class="btn small danger" data-act="del">Elimina aquesta IAIA</button></div></div>
    </details>
    </div></div>`;
}

/* ---------- IAIA general volume ---------- */
// A single value, stored by the Raspberry. The app shows the LAST value the Pi confirmed; a requested change stays "Aplicant…" until the ack.
function volHtml(id) {
  const v = S.vol[id], vp = S.volp[id] || {}, o = reachable(id), known = !!v;
  const shown = vp.drag && vp.target != null ? vp.target : known ? v.pct : 50;
  const stale = known && !o ? `<p class="hint warn" style="margin:6px 0 0">${offReason()}: aquest valor (${v.pct} %) pot no estar actualitzat. Vist ${ago(v.ts)}.</p>` : '';
  const pend = vp.busy || vp.target != null && known && vp.target !== v.pct ? `<span class="small sub"> · Aplicant ${vp.target} %…</span>` : '';
  const err = vp.err ? `<p class="hint warn" style="margin:6px 0 0">${esc(vp.err)}</p>` : '';
  return `<div class="row"><div><div style="font-weight:600">Volum de les reproduccions de la IAIA</div><div class="hint" style="margin:2px 0 0">Veu, missatges, àudios, recordatoris i temporitzadors. No és el volum del teu mòbil.</div></div>
    <div class="vbig" aria-live="polite"><b id="volpct">${known || vp.drag ? shown + ' %' : '— %'}</b>${pend}</div></div>
    <div class="volrow"><button class="btn small ghost" type="button" data-act="volminus" aria-label="Baixa el volum" ${o ? '' : 'disabled'}>−</button>
      <input type="range" id="volr" min="0" max="100" step="5" value="${shown}" aria-label="Volum d’IAIA" ${o ? '' : 'disabled'}>
      <button class="btn small ghost" type="button" data-act="volplus" aria-label="Puja el volum" ${o ? '' : 'disabled'}>+</button></div>
    <button class="btn small ghost" type="button" data-act="volreset" ${o ? '' : 'disabled'}>Restablir (50 %)</button>${err}${stale}
    <p class="hint" style="margin:8px 0 0">${o ? '' : offReason() + ': ara no es pot canviar el volum.'}</p>`;
}
const volTimers = {};
async function volApply(id, op) {
  const vp = S.volp[id] = S.volp[id] || {};
  vp.busy = true; vp.err = '';
  if (op.op === 'set') vp.target = op.pct;
  const q = $('#volpanel'); if (q && !vp.drag) q.innerHTML = volHtml(id);
  try {
    const r = await S.tr.volSend(id, op);
    S.vol[id] = { pct: r.pct, rev: r.rev || 0, ts: Date.now() }; store.save('vol', S.vol);
    vp.busy = false;
    if (!vp.drag && (op.op !== 'set' || vp.target === op.pct)) delete S.volp[id];     // if there is a newer value in progress, it is not lost
  } catch (e) {
    vp.busy = false; vp.err = e.message === 'offline' ? 'La IAIA no està connectada.' : e.message === 'timeout' ? 'La IAIA no ha confirmat el canvi. Torna-ho a provar.' : e.message;
    if (!vp.drag) vp.target = null;
  }
  const q2 = $('#volpanel'); if (q2 && !(S.volp[id] && S.volp[id].drag)) q2.innerHTML = volHtml(id);
}
function volDelta(id, d) { volApply(id, { op: 'delta', delta: d }); }   // relative to the value the Pi has right now: does not clash with other family members
function volSlide(id, val, final) {   // rate limit: at most one command every 400 ms, without overlapping, and the final value is ALWAYS sent
  const vp = S.volp[id] = S.volp[id] || {};
  vp.target = val; vp.drag = !final; vp.err = '';
  const t = $('#volpct'); if (t) t.textContent = val + ' %';
  clearTimeout(volTimers[id]);
  const go = async () => {
    volTimers[id] = null;
    const cur = S.volp[id]; if (!cur || cur.target == null) return;
    if (cur.busy) { volTimers[id] = setTimeout(go, 150); return; }       // a single command in flight: the last one prevails
    cur.last = Date.now();
    volApply(id, { op: 'set', pct: cur.target });
  };
  if (final) { volTimers[id] = null; return go(); }
  volTimers[id] = setTimeout(go, Math.max(0, 400 - (Date.now() - (vp.last || 0))));
}
document.addEventListener('input', e => { if (e.target && e.target.id === 'volr') volSlide(cur(), +e.target.value, false); });
document.addEventListener('change', e => { if (e.target && e.target.id === 'volr') volSlide(cur(), +e.target.value, true); });

/* ---------- System status and Reminders (new sections) ---------- */
const SVC_NAMES = { 'ovos-messagebus': 'Comunicació interna', 'ovos-skills': 'Trucades i recordatoris', 'ovos-listener': 'Escolta', 'ovos-audio': 'Veu i so', 'ovos-phal': 'Aparells connectats' };
const CAUSES = { temp: 'temperatura alta', ram: 'memòria plena', disk: 'poc espai lliure' };
const causeOf = k => CAUSES[k] || `«${SVC_NAMES[k.slice(4)] || k.slice(4)}» no funciona`;
const LV = { ok: ['✓', 'Correcte'], warn: ['⚠', 'Atenció'], err: ['✕', 'Error'] };
const lvlOf = (v, warn, err) => v >= err ? 'err' : v >= warn ? 'warn' : 'ok';
const worst = ls => ls.includes('err') ? 'err' : ls.includes('warn') ? 'warn' : 'ok';
const fmtB = b => b >= 1073741824 ? (b / 1073741824).toFixed(1).replace('.', ',') + ' GB' : Math.round(b / 1048576) + ' MB';
const fmtUp = s => { const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`; };
function sysLevels(sy) {
  if (!sy) return null;
  const L = {};
  if (typeof sy.temp === 'number') L.temp = lvlOf(sy.temp, 70, 80);
  if (sy.ram) L.ram = lvlOf(100 * sy.ram.used / sy.ram.total, 85, 95);
  if (sy.disk) L.disk = lvlOf(100 * sy.disk.used / sy.disk.total, 80, 90);
  if (sy.svc) Object.entries(sy.svc).forEach(([k, v]) => { L['svc-' + k] = v === false ? 'err' : 'ok'; });
  return L;
}
const sysFresh = id => { const sy = S.sys[id]; return !!(sy && reachable(id) && Date.now() - sy.ts * 1000 < STALE_MS * 2); };
const MAD = { timeZone: 'Europe/Madrid' };
const madDay = d => d.toLocaleDateString('sv-SE', MAD);
const dayName = (d, dp) => { const t = madDay(new Date()), m = madDay(new Date(Date.now() + 86400000)); const n = dp === t ? 'Avui' : dp === m ? 'Demà' : d.toLocaleDateString('ca', { weekday: 'long', day: 'numeric', month: 'long' }); return n.charAt(0).toUpperCase() + n.slice(1); };
function dtCa(iso) {   // always in Madrid time, which is IAIA's
  const d = new Date(iso); if (isNaN(d)) return '';
  return dayName(d, madDay(d)) + ' · ' + d.toLocaleTimeString('ca', Object.assign({ hour: '2-digit', minute: '2-digit' }, MAD));
}
const hhmmCa = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleTimeString('ca', Object.assign({ hour: '2-digit', minute: '2-digit' }, MAD)); };
const dtLocalCa = ls => { const [dp, tp] = ls.split('T'); return dayName(new Date(dp + 'T12:00:00'), dp) + ' · ' + tp; };   // "YYYY-MM-DDTHH:MM", already in Madrid time
const nowMad = () => new Date().toLocaleString('sv-SE', MAD).replace(' ', 'T').slice(0, 16);   // "YYYY-MM-DDTHH:MM" now in Madrid
function sysTile(id) {
  const sy = S.sys[id], L = sysLevels(sy), w = L ? worst(Object.values(L)) : null, fresh = sysFresh(id);
  const bad = L ? Object.keys(L).filter(k => L[k] !== 'ok').sort((a, b) => (L[b] === 'err') - (L[a] === 'err')) : [];
  const what = bad.length ? causeOf(bad[0]) + (bad.length > 1 ? ` i ${bad.length - 1} més` : '') : 'tot correcte';
  const sline = !sy ? 'Encara sense dades' : what.charAt(0).toUpperCase() + what.slice(1) + (fresh ? '' : ' · no actualitzat');
  return `<a class="card tile" href="#s-${esc(id)}"><div class="ico">🩺</div><div class="meta"><div class="name">Estat del sistema</div><div class="small ${w ? 'lv-' + w : ''}">${w ? LV[w][0] + ' ' : ''}${esc(sline)}</div></div><span class="chev">›</span></a>`;
}
function remTile(id) {
  const rm = S.rem[id], pend = rm ? rm.items.filter(i => i.state === 'pending').length : null;
  const rline = rm ? (pend ? `${pend} ${pend === 1 ? 'pendent' : 'pendents'}` : 'Cap pendent') : 'Encara sense dades';
  return `<a class="card tile" href="#r-${esc(id)}"><div class="ico">📅</div><div class="meta"><div class="name">Recordatoris</div><div class="small">${esc(rline)}</div></div><span class="chev">›</span></a>`;
}
function metricHtml(label, big, sub, lv, pct) {
  return `<div class="metric lv-${lv}"><div class="mh"><span>${label}</span><span class="lvb">${LV[lv][0]} ${LV[lv][1]}</span></div><div class="mv">${big}</div>${pct != null ? `<div class="bar"><i style="width:${Math.min(100, Math.max(2, pct))}%"></i></div>` : ''}<div class="small">${sub}</div></div>`;
}
function sysAlerts(id) {
  const by = new Map();
  (S.hist[id] || []).filter(h => h.kind === 'alert' && h.category === 'system').forEach(h => by.set(h.id, { text: h.text, t: (h.t || 0) * 1000 }));
  (S.logs[id] || []).filter(l => l.cat === 'system').forEach(l => { if (!by.has(l.mid)) by.set(l.mid, { text: l.text, t: l.t }); });
  return [...by.values()].sort((a, b) => b.t - a.t).slice(0, 30);
}
function vSys(d) {
  const sy = S.sys[d.id], L = sysLevels(sy), o = reachable(d.id), fresh = sysFresh(d.id) && o;
  const back = `<a class="back" href="#d-${esc(d.id)}">‹ ${esc(d.name)}</a>`;
  const head = `<header class="top"><div><h1>Estat del sistema</h1><p class="sub">${esc(d.name)} · ${esc(d.id)}</p></div>${pillHtml(d.id)}</header>`;
  const al = sysAlerts(d.id);
  const alerts = `<h2>Alertes i errors importants</h2><div class="panel">${al.length ? `<ul class="log">${al.map(a => `<li class="avis avis-system"><div><div class="t av">⚠️ Alerta del sistema</div><div>${esc(a.text.replace(/^Alerta del sistema:\s*/, '').replace(/^./, c => c.toUpperCase()))}</div><div class="t">${esc(dtCa(new Date(a.t).toISOString()))}</div></div></li>`).join('')}</ul>` : '<p class="hint" style="margin:0">Cap alerta tècnica recent.</p>'}</div>`;
  if (!sy) return `${back}${head}<div class="empty"><div class="big">🩺</div><p>Encara no hi ha dades d’aquesta IAIA. Apareixeran quan estigui connectada.</p></div>${alerts}`;
  const stale = fresh ? '' : `<div class="stale">⚠ ${o ? 'Dades antigues' : offReason()}: es mostren les últimes dades disponibles, <b>no actualitzades</b> (${esc(ago(sy.ts * 1000))}).</div>`;
  const m = [];
  if (typeof sy.temp === 'number') m.push(metricHtml('🌡️ Temperatura', sy.temp.toFixed(1).replace('.', ',') + ' °C', 'Avís a partir de 70 °C; error a 80 °C', L.temp, sy.temp));
  if (sy.ram) { const p = 100 * sy.ram.used / sy.ram.total; m.push(metricHtml('🧠 Memòria RAM', Math.round(p) + ' % en ús', `${fmtB(sy.ram.used)} usats · ${fmtB(sy.ram.total - sy.ram.used)} lliures de ${fmtB(sy.ram.total)}`, L.ram, p)); }
  if (sy.disk) { const p = 100 * sy.disk.used / sy.disk.total; m.push(metricHtml('💾 Emmagatzematge', Math.round(p) + ' % ple', `${fmtB(sy.disk.used)} usats · ${fmtB(sy.disk.total - sy.disk.used)} lliures de ${fmtB(sy.disk.total)}`, L.disk, p)); }
  const svc = sy.svc ? `<h2>Parts de la IAIA</h2><div class="panel"><ul class="log">${Object.entries(sy.svc).map(([k, v]) => { const lv = v === false ? 'err' : 'ok'; return `<li><div><div>${esc(SVC_NAMES[k] || k)}</div></div><span class="st ${lv === 'ok' ? 'ok' : 'fail'}">${v === false ? '✕ No funciona' : '✓ Funciona'}</span></li>`; }).join('')}</ul></div>` : '';
  return `${back}${head}${stale}
    <div class="sysgrid">${m.join('')}</div>
    <p class="hint upd">Última actualització: <b>${esc(new Date(sy.ts * 1000).toLocaleString('ca', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }))}</b> (${esc(ago(sy.ts * 1000))})${sy.up ? ' · encesa fa ' + esc(fmtUp(sy.up)) : ''}${fresh ? ' · s’actualitza sola cada 30 s' : ''}</p>
    <div class="twocol"><div>${svc}</div><div>${alerts}</div></div>`;
}
/* ---------- Reminders: full management (create, edit, enable/disable, cancel) ----------
   Operations go into a persistent queue on the phone and are sent to IAIA (cmd {type:'rem'}). A reminder does not
   show as confirmed until IAIA stores it and the confirmed list comes back over MQTT: meanwhile it says "Pendent de sincronització". */
const REPS = [['once', 'Una sola vegada'], ['daily', 'Cada dia'], ['weekly', 'Cada setmana'], ['monthly', 'Cada mes'], ['yearly', 'Cada any'], ['custom', 'Personalitzat']];
const DAYS = ['dl', 'dt', 'dc', 'dj', 'dv', 'ds', 'dg'];
const REP_NOUN = { days: ['dia', 'dies'], weeks: ['setmana', 'setmanes'], months: ['mes', 'mesos'] };
function repText(r) {
  r = r || { freq: 'once' }; const f = r.freq || 'once', n = r.interval || 1;
  let s;
  if (f === 'once') return 'Una sola vegada';
  if (f === 'custom') { const u = REP_NOUN[r.unit || 'days']; s = n === 1 ? 'Cada ' + u[0] : `Cada ${n} ${u[1]}`; if (r.unit === 'weeks' && r.days && r.days.length) s += ' (' + r.days.map(d => DAYS[d]).join(', ') + ')'; }
  else { const u = { daily: ['dia', 'dies'], weekly: ['setmana', 'setmanes'], monthly: ['mes', 'mesos'], yearly: ['any', 'anys'] }[f] || ['dia', 'dies']; s = n === 1 ? 'Cada ' + u[0] : `Cada ${n} ${u[1]}`; }
  if (r.until) { const [y, m, d] = r.until.split('-'); s += ` · fins al ${d}/${m}/${y}`; }
  return s;
}
const opid = () => 'op' + Date.now().toString(36) + uid();
const saveRemq = () => { store.save('remq', S.remq); store.save('remfail', S.remfail); };
function remEnqueue(id, op, label) { (S.remq[id] = S.remq[id] || []).push(Object.assign({ id: opid(), label: label || '' }, op)); saveRemq(); refresh(); remFlush(id); }
const remBusy = {}, remSending = {};   // remSending: {id: operation id on its way to IAIA (it can no longer be undone)}
async function remFlush(id) {
  if (remBusy[id]) return; remBusy[id] = true;
  try {
    while ((S.remq[id] || []).length && isOnline(id) && S.tr && S.tr.remSend) {
      const op = S.remq[id][0]; let j;
      remSending[id] = op.id;
      try { j = await S.tr.remSend(id, op); } catch { break; }       // no connection or no answer: it stays in the queue
      finally { delete remSending[id]; }
      if (!j.ok && j.error === 'no_disponible') break;               // IAIA cannot store it now: it will be retried
      S.remq[id] = (S.remq[id] || []).filter(o => o.id !== op.id);
      if (!j.ok && op.op === 'take') toast(j.msg || 'No s’ha pogut desar que te n’ocupes.', { sticky: true });
      if (!j.ok) (S.remfail[id] = S.remfail[id] || []).push({ opid: op.id, text: op.label || '', msg: j.msg || 'La IAIA no ha pogut fer el canvi.', code: j.error });
      saveRemq(); refresh();
    }
  } finally { remBusy[id] = false; }
}
const remFlushAll = () => S.devices.forEach(d => remFlush(d.id));
setInterval(() => { remFlushAll(); audFlushAll(); }, 10000);
const SONS = [['defecte', 'So per defecte'], ['campana', 'Campana'], ['suau', 'Suau'], ['digital', 'Digital'], ['melodia', 'Melodia'], ['alerta', 'Alerta']];
const PRIOS = [['normal', 'Normal', 5, 20], ['important', 'Important', 3, 15], ['molt', 'Molt important', 1, 5], ['no', 'No important']];   // value, text, notice every (min), limit (min)
const prioTxt = v => (PRIOS.find(p => p[0] === v) || PRIOS[0])[1];
const prioHint = v => { const p = PRIOS.find(x => x[0] === v) || PRIOS[0]; if (p[0] === 'no') return 'La IAIA ho diu només el dia i l’hora programats, una sola vegada, i no ho repeteix ni avisa els familiars.'; return `Si no confirmes, la IAIA repeteix l’avís cada ${p[2]} ${p[2] === 1 ? 'minut' : 'minuts'} i, passats ${p[3]} minuts, avisa els familiars.`; };
let soAudio = null;
function soPlay(id) {   // preview on the phone/computer; the real sound is played by IAIA
  try { if (soAudio) soAudio.pause(); soAudio = new Audio('so/' + id + '.wav'); const p = soAudio.play(); if (p && p.catch) p.catch(() => toast('No s’ha pogut reproduir el so.')); } catch (e) { toast('No s’ha pogut reproduir el so.'); }
}
function formFrom(it) {
  const f = { reason: '', date: '', time: '09:00', freq: 'once', interval: 1, unit: 'days', days: [], hasEnd: false, until: '', snd: 'defecte', prio: 'normal' };
  if (it) {
    const st = (it.start || it.when || '').slice(0, 16), r = it.rep || { freq: 'once' };
    Object.assign(f, { reason: it.reason || '', date: st.slice(0, 10), time: st.slice(11, 16), freq: r.freq || 'once', interval: r.interval || 1, unit: r.unit || 'days', days: (r.days || []).slice(), hasEnd: !!r.until, until: r.until || '', snd: SONS.some(x => x[0] === it.snd) ? it.snd : 'defecte', prio: PRIOS.some(p => p[0] === it.prio) ? it.prio : 'normal' });
  } else {   // next full hour, never a time that has already passed
    const n = nowMad(), h = +n.slice(11, 13) + 1, [y, m, day] = n.slice(0, 10).split('-').map(Number);
    if (h < 24) { f.date = n.slice(0, 10); f.time = String(h).padStart(2, '0') + ':00'; }
    else f.date = new Date(Date.UTC(y, m - 1, day + 1)).toISOString().slice(0, 10);
  }
  return f;
}
function repFrom(f) {
  if (f.freq === 'once') return { freq: 'once' };
  const r = { freq: f.freq, interval: f.freq === 'custom' ? f.interval : 1, until: f.hasEnd && f.until ? f.until : null };
  if (f.freq === 'custom') { r.unit = f.unit; if (f.unit === 'weeks') r.days = f.days.slice().sort(); }
  return r;
}
function remFormHtml(id) {
  const u = S.remui, f = u.f, ed = u.mode === 'edit';
  const opt = (v, t, cur) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${t}</option>`;
  const errAt = (...k) => u.err && k.includes(u.errField) ? `<p class="formerr" role="alert" id="rf-err">${esc(u.err)}</p>` : '';
  return `<form class="panel remform" data-rem="form" autocomplete="off" onsubmit="return false">
    <h2 style="margin:0 0 8px">${ed ? 'Edita el recordatori' : 'Nou recordatori'}</h2>
    <label for="rf-reason" style="margin-top:6px">Motiu (opcional)</label>
    <input type="text" id="rf-reason" data-rf="reason" maxlength="200" value="${esc(f.reason)}" placeholder="Per exemple: Visita al metge">
    <div class="two"><div><label for="rf-date">Data d’inici</label><input type="date" id="rf-date" data-rf="date" value="${esc(f.date)}" min="${esc(nowMad().slice(0, 10))}"></div>
      <div><label for="rf-time">Hora</label><input type="time" id="rf-time" data-rf="time" value="${esc(f.time)}"></div></div>${errAt('date', 'time')}
    <label for="rf-freq">Repetició</label>
    <select id="rf-freq" data-rf="freq">${REPS.map(([v, t]) => opt(v, t, f.freq)).join('')}</select>
    ${f.freq === 'custom' ? `<div class="two"><div><label for="rf-int">Cada</label><input type="number" id="rf-int" data-rf="interval" min="1" max="365" inputmode="numeric" value="${esc(f.interval)}"></div>
      <div><label for="rf-unit">&nbsp;</label><select id="rf-unit" data-rf="unit">${opt('days', 'dies', f.unit)}${opt('weeks', 'setmanes', f.unit)}${opt('months', 'mesos', f.unit)}</select></div></div>${errAt('int')}
      ${f.unit === 'weeks' ? `<label>Dies de la setmana <span class="hint" style="margin:0">(si no en tries cap, el de la data d’inici)</span></label><div class="chips" role="group" aria-label="Dies de la setmana">${DAYS.map((d, i) => `<button type="button" class="chip daychip ${f.days.includes(i) ? 'on' : ''}" data-act="rday" data-d="${i}" aria-pressed="${f.days.includes(i)}">${d}</button>`).join('')}</div>` : ''}` : ''}
    ${f.freq !== 'once' ? `<label>Final de la repetició</label><div class="seg" role="group"><button type="button" data-act="rend" data-v="0" class="${f.hasEnd ? '' : 'act'}">Sense final</button><button type="button" data-act="rend" data-v="1" class="${f.hasEnd ? 'act' : ''}">Fins al dia</button></div>
      ${f.hasEnd ? `<label for="rf-until">Última data</label><input type="date" id="rf-until" data-rf="until" value="${esc(f.until)}" min="${esc(f.date)}">${errAt('until')}` : ''}` : ''}
    <label for="rf-snd">So del recordatori</label>
    <div class="two"><div><select id="rf-snd" data-rf="snd">${SONS.map(([v, t]) => opt(v, t, f.snd)).join('')}</select></div><div><button type="button" class="btn small ghost" style="width:100%" data-act="sopreview">▶ Escolta</button></div></div>
    <label for="rf-prio">Importància del recordatori</label>
    <select id="rf-prio" data-rf="prio">${PRIOS.map(([v, t]) => opt(v, t, f.prio)).join('')}</select>
    <p class="hint" style="margin-top:6px">${esc(prioHint(f.prio))}</p>
    <div class="formbtns"><button type="button" class="btn" data-act="remsave">Desa el recordatori</button><button type="button" class="btn ghost" data-act="remformno">Cancel·la</button></div>
    <p class="hint" style="margin-top:10px">Hora de Madrid. Si la IAIA està desconnectada, es desarà al mòbil i s’enviarà quan torni a connectar-se.</p></form>`;
}
function remItemHtml(i, id, q) {
  const mine = q.filter(o => o.rid === i.id), sync = mine.length > 0, tg = mine.find(o => o.op === 'toggle'), off = tg ? !tg.enabled : i.enabled === false;
  const gone = mine.find(o => o.op === 'cancel'), undo = sync && !mine.some(o => o.id === remSending[id]);
  const rep = repText(i.rep), recurrent = i.rep && i.rep.freq && i.rep.freq !== 'once';
  const badges = `${off ? '<span class="bdg off">⏸ Desactivat</span>' : ''}${sync ? `<span class="bdg sync">↻ ${gone ? 'Es cancel·larà' : 'Pendent de sincronització'}</span>` : ''}`;
  return `<li class="remit ${off ? 'is-off' : ''}"><div class="remtop"><div><div class="t av">${esc(dtCa(i.when))}${recurrent ? ' · ↻' : ''}</div>
    <div>${i.reason ? esc(i.reason.charAt(0).toUpperCase() + i.reason.slice(1)) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div>
    <div class="t">${esc(rep)} · Importància: ${esc(prioTxt(i.prio))}</div>${badges ? `<div class="bdgs">${badges}</div>` : ''}</div></div>
    <div class="remact"><label class="sw2"><input type="checkbox" class="tog" data-act="remtoggle" data-rid="${esc(i.id)}" ${off ? '' : 'checked'} ${sync ? 'disabled' : ''} aria-label="Activat"><span>Activat</span></label>
      <button class="btn small ghost" data-act="remedit" data-rid="${esc(i.id)}" ${sync ? 'disabled' : ''}>Edita</button>
      <button class="btn small danger" data-act="remcancel" data-rid="${esc(i.id)}" ${sync ? 'disabled' : ''}>Elimina</button>
      ${undo ? `<button class="btn small ghost" data-act="remundo" data-rid="${esc(i.id)}">Desfés el canvi</button>` : ''}</div></li>`;
}
function vRem(d) {
  const rm = S.rem[d.id], o = reachable(d.id), q = S.remq[d.id] || [], fails = S.remfail[d.id] || [];
  const back = `<a class="back" href="#d-${esc(d.id)}">‹ ${esc(d.name)}</a>`;
  const head = `<header class="top"><div><h1>Recordatoris</h1><p class="sub">${esc(d.name)}</p></div><div class="topact">${pillHtml(d.id)}<button class="plus" data-act="remnew" aria-label="Nou recordatori" title="Nou recordatori"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button></div></header>`;
  const failH = fails.length ? `<div class="stale">${fails.map(f => `<div class="failrow"><span>✕ ${f.text ? `<b>${esc(f.text)}</b>: ` : ''}${esc(f.msg)}</span><button class="chip" data-act="remdismiss" data-opid="${esc(f.opid)}" aria-label="Tanca l’avís">×</button></div>`).join('')}</div>` : '';
  const offline = o ? '' : `<div class="stale">⚠ ${offReason()}${rm ? ` (última llista ${esc(ago(rm.upd * 1000))})` : ''}. Pots crear, editar o cancel·lar: els canvis es guarden al mòbil i s’envien quan torni a connectar-se.</div>`;
  const form = S.remui ? remFormHtml(d.id) : '';
  const items = rm ? rm.items : [];
  const pend = items.filter(i => i.state === 'pending').sort((a, b) => a.when.localeCompare(b.when));
  const done = items.filter(i => i.state !== 'pending').sort((a, b) => b.when.localeCompare(a.when));
  const adds = q.filter(x => x.op === 'add');
  const addLi = adds.map(x => `<li class="remit"><div class="remtop"><div><div class="t av">${esc(dtLocalCa(x.when_local))}${x.rep && x.rep.freq !== 'once' ? ' · ↻' : ''}</div><div>${x.reason ? esc(x.reason) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div><div class="t">${esc(repText(x.rep))}</div><div class="bdgs"><span class="bdg sync">↻ Pendent de sincronització</span></div></div></div>
    <div class="remact"><button class="btn small ghost" data-act="remdiscard" data-opid="${esc(x.id)}">Descarta</button></div></li>`).join('');
  const total = pend.length + adds.length;
  const none = '<p class="hint" style="margin:0">No hi ha recordatoris pendents</p>';
  const stateLbl = i => i.state === 'confirmed' ? '<span class="st ok">✓ Confirmat</span>' : i.state === 'awaiting' ? '<span class="st wait">Pendent de confirmació</span>' : i.state === 'unconfirmed' ? '<span class="st fail">Sense confirmació</span>' : i.state === 'cancelled' ? '<span class="st wait">Cancel·lat</span>' : i.state === 'done' ? '<span class="st ok">✓ Fet</span>' : i.state === 'missed' ? '<span class="st fail">No realitzat</span>' : '<span class="st wait">Acabat</span>';
  const confInfo = i => (i.attempts ? `Importància: ${prioTxt(i.prio)}${i.prio === 'no' ? '' : ' · Intents: ' + i.attempts}${i.taken_by ? ' · Se n’ocupa: ' + esc(i.taken_by) : ''}${i.state === 'confirmed' && i.confirmed ? ' · Confirmat a les ' + esc(hhmmCa(i.confirmed)) : ''}` : '');
  const doneLi = i => `<li><div><div class="t av">${esc(dtCa(i.when))}</div>${confInfo(i) ? `<div class="t">${confInfo(i)}</div>` : ''}<div>${i.reason ? esc(i.reason.charAt(0).toUpperCase() + i.reason.slice(1)) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div></div>${stateLbl(i)}</li>`;
  return `${back}${head}${failH}${offline}${form}
    <div class="twocol"><div><h2>Pendents <span class="cnt">${total}</span></h2><div class="panel">${total ? `<ul class="log">${addLi}${pend.map(i => remItemHtml(i, d.id, q)).join('')}</ul>` : none}</div></div>
    <div><h2>Realitzats <span class="cnt">${done.length}</span></h2><div class="panel">${done.length ? `<ul class="log">${done.map(doneLi).join('')}</ul>` : '<p class="hint" style="margin:0">Encara no se n’ha executat cap.</p>'}</div></div></div>
    <p class="hint">La llista es guarda a la IAIA; la veuen i la poden gestionar tots els familiars. També pots dir-li a la IAIA: «Recorda’m demà a les deu…».</p>`;
}

function vAdd() {
  const a = S.add;
  const bar = `<div class="steps">${[1, 2, 3].map(i => `<i class="${i <= a.step ? 'on' : ''}"></i>`).join('')}</div>`;
  const head = `<header class="top"><div><h1>Afegeix una IAIA</h1><p class="sub">Pas ${a.step} de 3</p></div>${connBadge()}</header>${bar}`;
  const err = a.err ? `<div class="note err">${esc(a.err)}</div>` : '';
  if (a.step === 1) {
    const bt = btSupported() ? 'Disponible en aquest navegador.' : (S.settings.mode === 'demo' ? 'Aquí es simula. A l’iPhone no existeix el Bluetooth web.' : 'No disponible en aquest navegador (iPhone/Safari no ho permet).');
    return head + `<p class="sub" style="margin-bottom:14px">Endolla la IAIA al corrent i espera que digui que està a punt.</p>
      <button class="opt" data-act="method" data-m="code"><span class="ico">🏷️</span><div><b>Amb el codi de l’etiqueta</b><span>Funciona a iPhone i Android. Escriu el número de sèrie IAIA-XXXX-XXXX.</span></div></button>
      <button class="opt" data-act="method" data-m="bt"><span class="ico">📡</span><div><b>Amb Bluetooth</b><span>${bt}</span></div></button>`;
  }
  if (a.step === 2 && a.method === 'code') {
    return head + `<div class="panel"><label for="code" style="margin-top:0">Número de sèrie</label>
      <input type="text" id="code" class="code" value="${esc(a.code)}" placeholder="IAIA-XXXX-XXXX" inputmode="text" autocomplete="off" autocapitalize="characters" spellcheck="false">
      <p class="hint">És a l’etiqueta de la base de la IAIA.</p>${err}
      ${S.settings.mode === 'demo' ? '<button class="chip" data-act="democode">Fes servir el codi de prova</button>' : ''}</div>
      <button class="btn block" id="pairbtn" data-act="pair" ${CODE_RE.test(a.code) && !a.busy ? '' : 'disabled'}>${a.busy ? 'Comprovant…' : 'Continua'}</button>
      <p style="text-align:center;margin-top:12px"><button class="chip" data-act="back1">‹ Canvia el mètode</button></p>`;
  }
  if (a.step === 2 && a.method === 'bt') {
    return head + `<div class="panel" style="text-align:center">${a.busy ? '<div class="radar">📡</div><b>Cercant la IAIA a prop…</b><p class="hint">Acosta el mòbil a la IAIA.</p>' : '<div class="radar" style="animation:none">📡</div><p class="hint">Busca una IAIA a prop per Bluetooth.</p>'}${err}</div>
      <button class="btn block" data-act="scan" ${a.busy ? 'disabled' : ''}>${a.busy ? 'Cercant…' : 'Cerca per Bluetooth'}</button>
      <p style="text-align:center;margin-top:12px"><button class="chip" data-act="back1">‹ Canvia el mètode</button></p>`;
  }
  const found = isDemo() ? `<div class="note">IAIA simulada: <b>${esc(a.code)}</b></div>`
    : a.seen ? `<div class="note ok">✓ IAIA trobada: <b>${esc(a.code)}</b></div>`
      : `<div class="note err">No hem rebut cap senyal de <b>${esc(a.code)}</b>. Comprova el codi. Si és correcte, la pots afegir i apareixerà quan es connecti.</div>`;
  return head + `${found}
    <div class="panel"><label for="nm" style="margin-top:0">Com la anomenem?</label>
    <input type="text" id="nm" value="${esc(a.name)}" maxlength="30" placeholder="IAIA de l’àvia">
    ${S.settings.name ? '' : '<label for="nm-me">El teu nom (perquè la família sàpiga qui escriu)</label><input type="text" id="nm-me" maxlength="30" placeholder="Per exemple: Maria" autocomplete="off">'}</div>
    <button class="btn block" data-act="save">${isDemo() || a.seen ? 'Afegeix a la meva llista' : 'Afegeix-la igualment'}</button>
    <p style="text-align:center;margin-top:12px"><button class="chip" data-act="back1">‹ Canvia el codi</button></p>`;
}

function vSet() {
  const s = S.settings, demo = s.mode === 'demo';
  const sim = demo ? `<h2>Simulador</h2><div class="panel"><p class="hint" style="margin:0 0 6px">Apaga una IAIA simulada per veure l’estat «Inactiva».</p>
    ${S.devices.length ? S.devices.map(d => `<div class="sw"><span>${esc(d.name)}</span><input type="checkbox" class="tog" data-act="power" data-id="${esc(d.id)}" ${S.tr.isOn(d.id) ? 'checked' : ''}></div>`).join('') : '<p class="hint">Afegeix primer una IAIA.</p>'}
    <div class="sw"><span>Veu al mòbil en enviar</span><input type="checkbox" class="tog" data-act="sound" ${s.sound ? 'checked' : ''}></div></div>` : '';
  const real = demo ? '' : `<div class="panel"><label for="url" style="margin-top:0">Adreça del servidor (broker MQTT)</label>
      <input type="url" id="url" value="${esc(s.url)}" placeholder="wss://servidor.exemple.cat:8884/mqtt" autocapitalize="off">
      <label for="usr">Usuari</label><input type="text" id="usr" value="${esc(s.user)}" autocapitalize="off" autocomplete="off">
      <label for="pw">Contrasenya</label><input type="password" id="pw" value="${esc(s.pass)}" autocomplete="off">
      <label for="pfx">Prefix dels temes (avançat)</label><input type="text" id="pfx" value="${esc(s.prefix)}" autocapitalize="off">
      <p class="hint">Es desen només en aquest mòbil. Fes servir un usuari amb permisos limitats als teus temes.</p>
      <div style="margin-top:12px"><button class="btn small" data-act="saveconn">Desa i connecta</button></div></div>`;
  return `<header class="top"><div><h1>Configuració</h1><p class="sub">Versió 0.1 (prototip)</p></div>${connBadge()}</header>
    <h2 style="margin-top:0">El teu nom</h2><div class="panel"><label for="myname" style="margin-top:0">Així et veurà la teva família als missatges</label>
      <div class="row"><input type="text" id="myname" value="${esc(s.name || '')}" maxlength="30" placeholder="Per exemple: Maria" autocomplete="off"><button class="btn small" data-act="savename">Desa</button></div></div>
    <h2>Aparença</h2><div class="panel">
      <div class="seg" role="group" aria-label="Tema">${SCHEMES.map(([v, n]) => `<button data-act="scheme" data-v="${v}" class="${theme.scheme === v ? 'act' : ''}">${n}</button>`).join('')}</div>
      <label>Color del tema</label>
      <div class="swatches" role="group" aria-label="Color del tema">${Object.entries(SEEDS).map(([k, [n, c]]) => `<button class="swatch ${theme.seed === k ? 'act' : ''}" data-act="seed" data-v="${k}" style="background:${c}" aria-label="${n}" aria-pressed="${theme.seed === k}" title="${n}"></button>`).join('')}</div>
    </div>
    <details class="mgmt" ${!demo && (!s.url || phoneOff()) ? 'open' : ''}><summary>Avançat: connexió</summary>
      <div class="seg" role="group" aria-label="Mode"><button data-act="mode" data-m="demo" class="${demo ? 'act' : ''}">Demostració</button><button data-act="mode" data-m="mqtt" class="${demo ? '' : 'act'}">Connexió real</button></div>
      <div style="margin-top:14px">${real}${sim}</div>
    </details>
    <h2>Dades</h2><div class="panel"><button class="btn small danger" data-act="reset">Esborra-ho tot en aquest mòbil</button></div>`;
}

/* ---------- render ---------- */
const app = $('#app');
const hash = () => location.hash.slice(1) || 'inicio';
function render(keep) {
  voiceAbort(); vmAbort();
  const h = hash(); let html;
  if (!S.settings.mode) { app.innerHTML = vWelcome(); return; }
  const id = pageId();
  if (id && S.at !== id) { S.since[id] = S.seen[id] ?? Date.now(); markSeen(id); }   // arriving: what came since last time is "new"
  S.at = id;
  if (h === 'nuevo') html = vAdd();
  else if (h === 'ajustes') html = vSet();
  else if (h.startsWith('d-') && dev(h.slice(2))) html = vDev(dev(h.slice(2)));
  else if (h.startsWith('s-') && dev(h.slice(2))) html = vSys(dev(h.slice(2)));
  else if (h.startsWith('r-') && dev(h.slice(2))) html = vRem(dev(h.slice(2)));
  else html = vHome();
  app.innerHTML = demoBar() + '<div id="connbar" aria-live="polite"></div>' + html + tabbar(h);
  syncConn();
  syncSend();
  if (id) audWarm(id).then(() => { audPaint(); });
  const then = S.then; S.then = '';
  if (then === 'voice' && id) vmStart();
  if (then && id) { const el = $(then === 'voice' ? '#vmbar' : '#msg'); if (el) { if (then === 'call') el.focus({ preventScroll: true }); (el.closest('.compose') || el).scrollIntoView({ block: 'start' }); } }
  if (!keep) window.scrollTo(0, 0);
}
// Call/send buttons, their hint and the progress box follow one rule in one place
function syncSend() {
  const id = pageId(); if (!id || !$('#call')) return;
  const o = reachable(id), job = S.busy[id], empty = !$('#msg').value.trim();
  const talking = voice.st === 'rec' || voice.st === 'proc';
  ['#call', '#send'].forEach(q => { $(q).disabled = !o || !!job || empty || talking; });
  $('#sendhint').textContent = !o ? offReason() + ': ara no es pot enviar.' : !canHear(id) ? 'La IAIA pot dir el missatge, però ara no pot escoltar la resposta.' : empty && !job ? 'Escriu un missatge per poder-lo enviar.' : '';
  $('#callbtns').hidden = !!(job || S.result[id]);
  setHtml('#callbar', callHtml(id));
}
function refresh() {   // live updates without touching what the user is typing
  if (!S.settings.mode) return;
  syncConn();
  const h = hash();
  if (h === 'nuevo') { const b = $('.top .badge'); if (b) b.outerHTML = connBadge(); return; }
  if (h === 'ajustes') { const b = $('.top .badge'); if (b) b.outerHTML = connBadge(); return; }
  const pid = pageId();
  if (pid) {
    const d = dev(pid);
    markSeen(pid);
    const st = $('#dst'); if (st) st.innerHTML = statusHtml(d);
    const dl = $('#dline'); if (dl) dl.textContent = statusLine(d);
    setHtml('#alerts', alertsHtml(pid));
    setHtml('#latest', latestHtml(pid));
    const lf = $('#logfilt'); if (lf) lf.innerHTML = filtHtml(pid);
    const lg = $('#log'); if (lg) lg.innerHTML = logHtml(pid);
    const vp = $('#volpanel'); if (vp && !(S.volp[pid] && S.volp[pid].drag)) vp.innerHTML = volHtml(pid);
    const pr = $('#pingres'); if (pr) pr.innerHTML = pingHtml(pid);
    setHtml('#remtile', remTile(pid));
    setHtml('#systile', sysTile(pid));
    setHtml('#mgmtsum', mgmtTitle(pid));
    syncSend();
    return;
  }
  if (h.startsWith('r-') && S.remui) return;   // the form is not repainted while the user is typing
  render(true);
}
setInterval(() => { if (/^[sr]-/.test(hash())) refresh(); }, 15000);   // "X min ago" during the day

/* ---------- voice dictation (Web Speech API, browser only; the text is not sent until the user decides) ---------- */
const voice = { st: 'idle', rec: null, base: '', last: '', fin: '', interim: '', err: '', msg: '', timer: null, trace: [], sid: 0, shared: null, endAt: 0, startT: null };
const speechCtor = () => window.SpeechRecognition || window.webkitSpeechRecognition;
const VOICE_ERR = {
  'not-allowed': 'No tinc permís per al micròfon. Permet-lo als ajustos del navegador i torna-ho a provar.',
  'service-not-allowed': 'El navegador no permet el dictat per veu. Fes servir el micròfon del teclat del mòbil.',
  'audio-capture': 'No es detecta cap micròfon.',
  'network': 'Cal connexió a internet per al dictat per veu.',
  'language-not-supported': 'El dictat en català no està disponible en aquest navegador.',
  'no-speech': 'No he sentit res. Torna-ho a provar.',
  'timeout': 'No s’ha pogut transcriure. Torna-ho a provar.',
  'unsupported': 'Aquest navegador no admet el dictat per veu. Fes servir el micròfon del teclat del mòbil.',
};
function voiceUI() {
  const bar = $('#vbar'), mic = $('#mic'); if (!bar || !mic) return;
  mic.classList.toggle('rec', voice.st === 'rec');
  mic.disabled = voice.st === 'proc';
  mic.setAttribute('aria-label', voice.st === 'rec' ? 'Atura la gravació' : 'Dicta el missatge amb la veu');
  syncSend();
  let h = '', cls = 'vbar';
  if (voice.st === 'rec') h = `<div class="vtxt"><span class="rd"></span><b>Gravant…</b> Parla ara, a prop del micròfon, i prem «Atura» quan acabis.</div>${joinCum([voice.acc, voice.fin, voice.interim]) ? `<div class="vint">${esc(joinCum([voice.acc, voice.fin, voice.interim]))}</div>` : ''}<div class="vact"><button class="btn small" type="button" data-act="vtoggle">⏹ Atura</button><button class="btn small ghost" type="button" data-act="vcancel">Cancel·la</button></div>`;
  else if (voice.st === 'proc') h = `<div class="vtxt"><b>Transcrivint…</b></div><div class="vact"><button class="btn small ghost" type="button" data-act="vcancel">Cancel·la</button></div>`;
  else if (voice.st === 'done') h = `<div class="vtxt">✔ <b>Text transcrit.</b> Revisa’l i corregeix-lo abans d’enviar-lo.</div><div class="vact"><button class="btn small ghost" type="button" data-act="vstart">🎤 Torna a gravar</button><button class="btn small ghost" type="button" data-act="vclear">Esborra</button></div>`;
  else if (voice.st === 'err') { cls += ' err'; h = `<div class="vtxt">⚠ ${esc(voice.msg)}</div><div class="vact"><button class="btn small ghost" type="button" data-act="vstart">🎤 Torna-ho a provar</button></div>`; }
  bar.className = cls; bar.hidden = !h; bar.innerHTML = h;
}
function voiceSet(st, msg) { voice.st = st; voice.msg = msg || ''; if (st === 'err') console.debug('dictation:', voice.trace.join(' › ')); voiceUI(); }
function voiceAbort() {   // cancels without touching the text (view change, app in background...)
  clearTimeout(voice.timer); clearTimeout(voice.startT);
  voice.sid++;                                   // late events from the previous session are ignored
  const r = voice.rec; voice.rec = null;
  if (r) { try { r.abort(); } catch (_) { } voice.endAt = Date.now(); }
  voice.st = 'idle'; voice.msg = ''; voice.interim = '';
}
function joinCum(parts) {   // Chrome Android repeats the accumulated text in every result: what is already there is not added
  let cur = '';
  for (let p of parts) {
    p = (p || '').replace(/\s+/g, ' ').trim(); if (!p) continue;
    if (!cur || p.toLowerCase().startsWith(cur.toLowerCase())) cur = p;
    else if (cur.toLowerCase().endsWith(p.toLowerCase())) continue;
    else cur += ' ' + p;
  }
  return cur;
}
function voiceListen() {   // starts a listening session; if the browser cuts it early, another can be started
  const C = speechCtor(); let r;
  // iPhone (WebKit): with a new recognizer on every tap, the second dictation often gets no audio because Safari still holds
  // the microphone of the first one. So on iOS the SAME object is always reused and there is a short wait between sessions.
  if (isIOS && voice.shared) r = voice.shared;
  else { try { r = new C(); } catch (_) { return false; } if (isIOS) voice.shared = r; }
  const sid = ++voice.sid;
  r.lang = 'ca-ES'; r.interimResults = true; r.maxAlternatives = 1;
  r.continuous = !isIOS;   // without cutting at the first pause (unreliable on iPhone, kept short there)
  voice.fin = ''; voice.interim = ''; voice.err = '';
  r.onresult = e => {
    if (sid !== voice.sid) return;
    const fs = []; let i2 = '';
    for (let i = 0; i < e.results.length; i++) { const x = e.results[i]; if (x.isFinal) fs.push(x[0].transcript); else i2 = x[0].transcript; }
    const f = joinCum(fs);
    voice.fin = f; voice.interim = i2; if (voice.st === 'rec') voiceUI();
  };
  r.onspeechend = () => { if (sid === voice.sid && voice.st === 'rec' && !r.continuous) voiceSet('proc'); };
  const tr = n => { if (sid === voice.sid) { voice.trace.push(n); if (voice.trace.length > 24) voice.trace.shift(); } };
  r.onstart = () => tr('start'); r.onaudiostart = () => tr('àudio'); r.onsoundstart = () => tr('so'); r.onspeechstart = () => tr('veu');
  r.onaudioend = () => tr('fi-àudio'); r.onnomatch = () => tr('sense-coincidència');
  r.onerror = e => { if (sid === voice.sid) { voice.err = e.error || 'error'; tr('error:' + voice.err); } };
  r.onend = () => { tr('fi'); voiceEnd(sid); };
  voice.rec = r;
  const fail = () => { if (sid === voice.sid) { voice.rec = null; voiceSet('err', 'No s’ha pogut iniciar el micròfon.'); } };
  const go = n => {
    if (sid !== voice.sid) return;
    try { r.start(); }
    catch (_) {   // iOS: "already started" if the previous session has not fully closed yet
      if (isIOS && n < 3) { try { r.abort(); } catch (_) { } voice.startT = setTimeout(() => go(n + 1), 400); } else fail();
    }
  };
  const wait = isIOS ? Math.max(0, 700 - (Date.now() - voice.endAt)) : 0;
  if (wait > 0) voice.startT = setTimeout(() => go(0), wait);
  else {
    try { r.start(); }
    catch (_) { if (isIOS) { try { r.abort(); } catch (_) { } voice.startT = setTimeout(() => go(1), 400); } else { voice.rec = null; return false; } }
  }
  return true;
}
function voiceStart() {
  if (vm.st === 'rec' || vm.st === 'ask') vmAbort();
  if (voice.st === 'rec' || voice.st === 'proc') return;
  if (vm.st === 'err') vmAbort();
  const ta = $('#msg'); if (!ta) return;
  if (!speechCtor()) return voiceSet('err', VOICE_ERR.unsupported);
  voice.base = ta.value === voice.last ? '' : ta.value;   // if the dictated text was not touched, it is replaced; otherwise it is appended
  voice.acc = ''; voice.tries = 0; voice.trace = [];
  voiceSet('rec');
  if (!voiceListen()) voiceSet('err', 'No s’ha pogut iniciar el micròfon.');
}
function voiceEnd(sid) {
  if (sid !== voice.sid || !voice.rec) return;
  clearTimeout(voice.timer); voice.rec = null; voice.endAt = Date.now();
  const txt = joinCum([voice.acc, voice.fin, voice.interim]);
  // the browser cut off without the user stopping: if there is nothing, retry (max. 2 times) before giving an error
  const retryable = !voice.err || voice.err === 'no-speech' || (isIOS && voice.err === 'aborted');
  if (voice.st === 'rec' && !txt && voice.tries < 2 && retryable) {
    voice.tries++; if (voiceListen()) return;
  }
  // the browser cut off because of a pause but there is already text: keep listening until the user presses "Atura"
  if (voice.st === 'rec' && txt && !voice.err && voice.tries < 6) {
    voice.tries++; voice.acc = txt; if (voiceListen()) return;
  }
  if (!txt) {
    if (voice.err === 'aborted' && !isIOS) return voiceSet('idle');
    return voiceSet('err', (VOICE_ERR[voice.err] || VOICE_ERR['no-speech']) + (isIOS && (!voice.err || voice.err === 'aborted' || voice.err === 'no-speech') ? ' Si continua sense sentir-me, tanca l’app i torna-la a obrir, o fes servir el micròfon del teclat.' : ''));
  }
  const ta = $('#msg'); if (!ta) return voiceSet('idle');
  const dict = txt.charAt(0).toUpperCase() + txt.slice(1);
  const merged = ((voice.base ? voice.base.trimEnd() + ' ' : '') + dict).slice(0, 300);
  setMsg(merged); voice.last = merged;
  voiceSet('done');
}
function voiceStop() {
  if (voice.st !== 'rec' || !voice.rec) return;
  const r = voice.rec, sid = voice.sid; voiceSet('proc');
  try { r.stop(); } catch (_) { }
  voice.timer = setTimeout(() => {
    if (sid === voice.sid && voice.rec === r) { voice.err = (voice.acc || voice.fin || voice.interim) ? '' : 'timeout'; try { r.abort(); } catch (_) { } voiceEnd(sid); }
  }, 8000);
}

/* ---------- actions ---------- */
function addLog(id, e) { if (isDemo()) e.sim = true; (S.logs[id] = S.logs[id] || []).unshift(e); S.logs[id] = S.logs[id].slice(0, 30); saveLogs(); }
function setMsg(text) { const ta = $('#msg'); if (!ta) return; ta.value = text; $('#cnt').textContent = text.length + '/300'; saveDraft(cur(), text); syncSend(); }
async function doSend(id, ask) {
  const text = $('#msg').value.trim();
  if (S.busy[id]) return toast('Espera que acabi l’enviament anterior.');
  if (!text) return toast('Escriu primer un missatge.');
  const e = { mid: uid(), text, t: Date.now(), state: 'sending', ask: !!ask, from: S.settings.name || '' };
  const job = S.busy[id] = { ask: !!ask, stage: 'sending', text }; delete S.result[id];
  const stopped = new Promise((_, rej) => { job.stop = () => rej(Object.assign(new Error('stopped'), { stopped: true })); });
  const step = st => { if (S.busy[id] !== job) return; job.stage = e.state = st; saveLogs(); refresh(); };
  addLog(id, e); refresh();
  try {
    if (ask) {
      const r = await Promise.race([S.tr.ask(id, text, step, e.mid), stopped]);
      if (r.text) { e.state = 'replied'; e.reply = r.text; } else e.state = 'noreply';
      S.result[id] = { state: e.state, text, reply: r.text, sim: e.sim };
      if (pageId() === id) S.since[id] = Date.now();   // watched live: not "new"
      else toast(r.text ? (e.sim ? 'Resposta inventada: ' : 'Ha respost: ') + r.text.slice(0, 200) : 'La persona no ha respost.', { sticky: true });
    } else {
      await Promise.race([S.tr.send(id, text, step, e.mid), stopped]);
      e.state = 'said'; toast(e.sim ? 'Enviament simulat ✓' : 'La IAIA ha parlat ✓');
    }
    if ((S.draft[id] || '').trim() === text) saveDraft(id, '');   // sent: empty the box unless something new was typed
    const ta = pageId() === id ? $('#msg') : null; if (ta && ta.value.trim() === text) setMsg('');
  } catch (err) {
    if (err.stopped) { e.state = 'stopped'; toast('Has deixat d’esperar. La IAIA pot dir el missatge igualment.'); }
    else { e.state = 'failed'; e.err = err.message; if (ask) S.result[id] = { state: 'failed', text, err: err.message }; if (!ask || pageId() !== id) toast(err.message, { sticky: true }); }
  }
  delete S.busy[id]; saveLogs(); refresh();
}
const stopAllWaits = () => Object.values(S.busy).forEach(j => j.stop());
async function doPing(id) {
  const btn = $('#ping'); if (btn.dataset.busy) return;
  const r = { t: Date.now(), wait: true }; (S.pings[id] = S.pings[id] || []).unshift(r);
  btn.dataset.busy = '1'; btn.disabled = true; refresh();
  try { Object.assign(r, await S.tr.ping(id), { ok: true }); }
  catch (err) { Object.assign(r, { ok: false, err: err.message }); }
  r.wait = false; delete btn.dataset.busy; btn.disabled = false; refresh();
}
function finishPair(id) {
  S.add.code = id; S.add.step = 3; S.add.busy = false; S.add.err = '';
  render();
}
// Made-up content so the demo can show an alert and a message (always under the demo banner)
function demoSeed(id) {
  S.rem[id] = { upd: Math.floor(Date.now() / 1000), take: true, items: [{ id: 'demo-1', when: iso(Date.now() - 3600000), reason: 'Prendre la pastilla', state: 'unconfirmed', prio: 'molt', rep: { freq: 'once' }, enabled: true, rev: 1, attempts: 5 }] };
  store.save('rem', S.rem);
  addLog(id, { mid: uid(), text: 'Demà vine a dinar, que faré sopa.', t: Date.now() - 600000, state: 'incoming', source: 'iaia_voluntary' });
  S.seen[id] = Date.now() - 3600000; store.save('seen', S.seen);
}
const actions = {
  remnew() { S.remui = { mode: 'new', f: formFrom(null), err: '' }; render(true); setTimeout(() => { const e = $('#rf-reason'); if (e) e.focus(); }, 50); },
  remedit(el) { const id = cur(), it = ((S.rem[id] || {}).items || []).find(i => i.id === el.dataset.rid); if (!it) return; S.remui = { mode: 'edit', rid: it.id, rev: it.rev, f: formFrom(it), err: '' }; render(true); },
  sopreview() { const e = $('#rf-snd'); soPlay(e ? e.value : 'defecte'); },
  remformno() { S.remui = null; render(true); },
  take(el) {
    const id = el.dataset.id, a = alertsFor(id).find(x => x.rid === el.dataset.rid); if (!a) return;
    if (!S.settings.name) { toast('Primer posa el teu nom, perquè la família sàpiga qui se n’ocupa.', { sticky: true }); location.hash = 'ajustes'; return; }
    remEnqueue(id, { op: 'take', rid: a.rid, rev: a.rev }, a.reason || 'Recordatori');
  },
  askabout(el) {
    const id = el.dataset.id;
    if (pageId() !== id) { if (!S.draft[id]) saveDraft(id, el.dataset.text); S.then = 'call'; location.hash = 'd-' + id; return; }   // from the list
    delete S.result[id]; if (!$('#msg').value.trim()) setMsg(el.dataset.text); else syncSend(); const t = $('#msg'); t.focus({ preventScroll: true }); t.closest('.compose').scrollIntoView({ block: 'start' }); },
  gocall(el) { S.then = 'call'; location.hash = 'd-' + el.dataset.id; },
  govoice(el) { if (el.dataset.id) { S.then = 'voice'; location.hash = 'd-' + el.dataset.id; return; } delete S.result[cur()]; syncSend(); vmStart(); },
  answer() { delete S.result[cur()]; setMsg(''); $('#msg').focus(); },
  closeresult() { delete S.result[cur()]; syncSend(); $('#msg').focus({ preventScroll: true }); },
  recall() { const id = cur(), r = S.result[id]; if (!r) return; delete S.result[id]; setMsg(r.text); doSend(id, true); },
  reconnect() { stopAllWaits(); useTransport(); },
  stopwait() { const j = S.busy[cur()]; if (j) j.stop(); },
  choose(el) { S.settings.mode = el.dataset.m; store.save('settings', S.settings); useTransport(); location.hash = el.dataset.m === 'mqtt' ? 'ajustes' : 'inicio'; render(); },
  rday(el) { const f = S.remui.f, d = +el.dataset.d; f.days = f.days.includes(d) ? f.days.filter(x => x !== d) : f.days.concat(d); render(true); },
  rend(el) { S.remui.f.hasEnd = el.dataset.v === '1'; if (!S.remui.f.hasEnd) S.remui.f.until = ''; render(true); },
  remsave() {
    const id = cur(), u = S.remui, f = u.f;
    const bad = !f.date ? ['date', 'Escull la data.'] : !f.time ? ['time', 'Escull l’hora.']
      : f.freq === 'once' && (f.date + 'T' + f.time) <= nowMad() ? ['time', 'La data i l’hora ja han passat.']
      : f.freq === 'custom' && !(f.interval >= 1 && f.interval <= 365) ? ['int', 'La repetició ha de ser d’entre 1 i 365.']
      : f.freq !== 'once' && f.hasEnd && !f.until ? ['until', 'Escull la data en què acaba la repetició o tria «Sense final».']
      : f.freq !== 'once' && f.hasEnd && f.until < f.date ? ['until', 'La data final no pot ser anterior a l’inici.'] : null;
    [u.errField, u.err] = bad || ['', ''];
    if (bad) {
      render(true);
      const el = $('#rf-' + u.errField); if (el) { el.setAttribute('aria-invalid', 'true'); el.setAttribute('aria-describedby', 'rf-err'); el.focus(); el.scrollIntoView({ block: 'center' }); }
      return;
    }
    const op = { op: u.mode === 'edit' ? 'edit' : 'add', rid: u.mode === 'edit' ? u.rid : uid() + uid(), reason: f.reason.trim(), when_local: f.date + 'T' + f.time, rep: repFrom(f), snd: f.snd, prio: f.prio };
    if (u.mode === 'edit') op.rev = u.rev;
    S.remui = null; remEnqueue(id, op, f.reason.trim() || 'Recordatori'); toast(isOnline(id) ? 'Enviant a la IAIA…' : 'Desat al mòbil: s’enviarà quan la IAIA estigui connectada.');
  },
  remtoggle(el) { const id = cur(); const it = ((S.rem[id] || {}).items || []).find(i => i.id === el.dataset.rid); remEnqueue(id, { op: 'toggle', rid: el.dataset.rid, enabled: el.checked, rev: it && it.rev }, it && it.reason); },
  async remcancel(el) {
    const id = cur(), rid = el.dataset.rid, it = ((S.rem[id] || {}).items || []).find(i => i.id === rid); if (!it) return;
    const rec = it.rep && it.rep.freq && it.rep.freq !== 'once', name = it.reason ? `«${it.reason}»` : 'sense motiu';
    const scope = await askDialog('Eliminar el recordatori',
      rec ? `El recordatori ${name} es repeteix (${repText(it.rep)}). Què vols eliminar?` : `Vols eliminar el recordatori ${name} del ${dtCa(it.when)}? Deixarà d’avisar la persona gran.`,
      rec ? [['one', 'Només la propera vegada'], ['all', 'Tota la repetició', 'danger']] : [['all', 'Sí, elimina’l', 'danger']]);
    if (scope) remEnqueue(id, { op: 'cancel', rid, scope }, it.reason);
  },
  remundo(el) { const id = cur(); S.remq[id] = (S.remq[id] || []).filter(o => o.rid !== el.dataset.rid || o.id === remSending[id]); saveRemq(); render(true); },
  remdismiss(el) { const id = cur(); S.remfail[id] = (S.remfail[id] || []).filter(f => f.opid !== el.dataset.opid); saveRemq(); render(true); },
  remdiscard(el) { const id = cur(); S.remq[id] = (S.remq[id] || []).filter(o => o.id !== el.dataset.opid); saveRemq(); render(true); },
  hideinstall() { store.save('hideInstall', true); render(); },
  async install() { if (deferredInstall) { deferredInstall.prompt(); deferredInstall = null; render(); } },
  preset(el) {   // never overwrites what the user wrote: a preset is added after it
    const cur = $('#msg').value.trim(), t = el.dataset.t;
    setMsg(!cur || PRESETS.includes(cur) ? t : (cur + ' ' + t).slice(0, 300));
  },
  vtoggle() { voice.st === 'rec' ? voiceStop() : voiceStart(); },
  vmtoggle() { vm.st === 'rec' ? vmStop() : vmStart(); },
  vmsend() { vmSend(cur()); },
  vmredo() { vmStart(); },
  vmcancel() { vmAbort(); },
  aplay(el) { audToggle(cur(), el.dataset.aid); },
  audretry(el) { const id = cur(), e = (S.audq[id] || []).find(x => x.id === el.dataset.aid); if (e) { e.st = 'pending'; e.err = ''; setLogState(id, e.id, 'a_pending'); saveAudq(); refresh(); audFlush(id); } },
  audiscard(el) { audDiscard(cur(), el.dataset.aid); },
  logf(el) { const id = cur(); S.logf[id] = el.dataset.f; refresh(); },
  volminus() { volDelta(cur(), -10); },
  volplus() { volDelta(cur(), 10); },
  volreset() { volApply(cur(), { op: 'reset' }); },
  vstart() { voiceStart(); },
  vcancel() { voiceAbort(); voiceUI(); },
  vclear() { setMsg(''); voice.last = ''; voiceSet('idle'); },
  send() { doSend(cur(), false); },
  call() { doSend(cur(), true); },
  ping() { doPing(cur()); },
  rename() {
    const id = cur(), v = $('#rn').value.trim(); if (!v) return toast('El nom no pot estar buit.');
    dev(id).name = v; saveDevices(); $('#dname').textContent = v; toast('Nom desat');
  },
  async del() {
    const id = cur(), d = dev(id);
    if (!await askDialog(`Eliminar «${d.name}»?`, 'S’esborraran d’aquest mòbil els missatges guardats d’aquesta IAIA i tot el que encara no s’hagi enviat. La IAIA i l’historial de la família no canvien.', [['ok', 'Sí, elimina-la', 'danger']])) return;
    if (S.busy[id]) S.busy[id].stop();
    S.tr.unwatch(id);
    (S.audq[id] || []).forEach(e => audBlob.del('out', e.id)); delete S.audq[id]; saveAudq(); delete S.remq[id]; delete S.remfail[id]; saveRemq(); saveDraft(id, '');
    S.devices = S.devices.filter(x => x.id !== id); delete S.logs[id]; delete S.hist[id]; store.save('hist', S.hist); delete S.seen[id]; store.save('seen', S.seen); delete S.result[id]; S.at = ''; saveDevices(); saveLogs();
    if (hash() === 'inicio') render(); else location.hash = 'inicio'; toast('IAIA eliminada');
  },
  method(el) { S.add = Object.assign(S.add, { method: el.dataset.m, step: 2, err: '', code: '', busy: false }); render(); },
  back1() { S.add.step = 1; S.add.err = ''; render(); },
  democode() { S.add.code = 'IAIA-DEMO-0001'; render(); },
  async pair() {
    S.add.busy = true; S.add.err = ''; render();
    try { if (dev(S.add.code)) throw new Error('Aquesta IAIA ja és a la teva llista.'); const r = await S.tr.pair(S.add.code); S.add.seen = r.seen; finishPair(r.id); }
    catch (e) { S.add.busy = false; S.add.err = e.message; render(); }
  },
  async scan() {
    S.add.busy = true; S.add.err = ''; render();
    try {
      const r = await scanBT();
      if (CODE_RE.test(r.code)) { if (dev(r.code)) throw new Error('Aquesta IAIA ja és a la teva llista.'); const p = await S.tr.pair(r.code); S.add.seen = p.seen; finishPair(p.id); }
      else { S.add.method = 'code'; S.add.busy = false; S.add.err = `Trobada «${r.name}», però falta confirmar: escriu el codi de l’etiqueta.`; render(); }
    } catch (e) { S.add.busy = false; S.add.err = e.name === 'NotFoundError' ? 'No has triat cap IAIA.' : e.message; render(); }
  },
  save() {
    const name = ($('#nm').value || '').trim() || 'IAIA', id = S.add.code;
    const me = $('#nm-me'); if (me && me.value.trim()) { S.settings.name = me.value.replace(/\s+/g, ' ').trim().slice(0, 30); store.save('settings', S.settings); }
    S.devices.push({ id, name }); saveDevices(); S.tr.watch(id);
    if (isDemo()) demoSeed(id);
    S.add = { step: 1, method: null, code: '', name: 'IAIA', busy: false, err: '', found: '' };
    location.hash = 'd-' + id; toast('IAIA afegida ✓');
  },
  scheme(el) { theme.scheme = el.dataset.v; store.save('theme', theme); applyTheme(); render(true); },
  seed(el) { theme.seed = el.dataset.v; store.save('theme', theme); applyTheme(); render(true); },
  mode(el) { stopAllWaits(); S.settings.mode = el.dataset.m; store.save('settings', S.settings); useTransport(); render(); },
  saveconn() {
    Object.assign(S.settings, { url: $('#url').value.trim(), user: $('#usr').value.trim(), pass: $('#pw').value, prefix: $('#pfx').value.trim() || 'iaia' });
    stopAllWaits(); store.save('settings', S.settings); useTransport(); toast('Connectant…');
  },
  power(el) { S.tr.setPower(el.dataset.id, el.checked); toast(el.checked ? 'IAIA encesa' : 'IAIA apagada'); },
  savename() { S.settings.name = ($('#myname').value || '').replace(/\s+/g, ' ').trim().slice(0, 30); store.save('settings', S.settings); toast(S.settings.name ? 'Nom desat: ' + S.settings.name : 'Nom esborrat'); },
  sound(el) { S.settings.sound = el.checked; store.save('settings', S.settings); },
  async reset() {
    if (!await askDialog('Esborrar-ho tot?', 'S’esborraran d’aquest mòbil les IAIA afegides, les dades de connexió, el teu nom i tot el que encara no s’hagi enviat. La IAIA no canvia.', [['ok', 'Sí, esborra-ho tot', 'danger']])) return;
    try { Object.keys(localStorage).filter(k => k.startsWith('iaia.')).forEach(k => localStorage.removeItem(k)); } catch { }
    location.hash = 'inicio'; location.reload();
  }
};
app.addEventListener('input', e => {   // reminders form: what is typed is saved in the state (without repainting)
  const el = e.target.closest('[data-rf]'); if (!el || !S.remui) return; const k = el.dataset.rf;
  S.remui.f[k] = k === 'interval' ? parseInt(el.value, 10) || 0 : el.value;
});
app.addEventListener('change', e => {   // fields that change which others are visible do repaint
  const el = e.target.closest('[data-rf]'); if (!el || !S.remui) return; const k = el.dataset.rf;
  if (k === 'freq' || k === 'unit' || k === 'prio') { S.remui.f[k] = el.value; render(true); }
});
app.addEventListener('click', e => { const el = e.target.closest('[data-act]'); if (el && el.type !== 'checkbox' && actions[el.dataset.act]) actions[el.dataset.act](el); });
app.addEventListener('change', e => { const el = e.target.closest('[data-act]'); if (el && el.type === 'checkbox' && actions[el.dataset.act]) actions[el.dataset.act](el); });
app.addEventListener('input', e => {
  if (e.target.id === 'msg') { $('#cnt').textContent = e.target.value.length + '/300'; saveDraft(cur(), e.target.value); syncSend(); }
  if (e.target.id === 'code') {
    const raw = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12);
    const f = [raw.slice(0, 4), raw.slice(4, 8), raw.slice(8, 12)].filter(Boolean).join('-');
    e.target.value = f; S.add.code = f; S.add.err = '';
    const b = $('#pairbtn'); if (b) b.disabled = !CODE_RE.test(f);
  }
});
app.addEventListener('toggle', e => { if (e.target.id === 'mgmt') S.mgmt = e.target.open; }, true);
window.addEventListener('hashchange', () => { document.querySelectorAll('dialog.dlg').forEach(d => d.close('')); render(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden && (voice.st === 'rec' || voice.st === 'proc')) { voiceAbort(); voiceUI(); }
  if (document.hidden && (vm.st === 'rec' || vm.st === 'ask')) { vmAbort(); toast('Gravació cancel·lada'); }
});


/* ---------- voice messages: recording, send queue, download and player ---------- */
const AUD_MAX_S = 60, AUD_MIN_S = 1, AUD_CHUNK = 36000;
function b64(u8) { let t = ''; for (let i = 0; i < u8.length; i += 0x8000) t += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(t); }
function unb64(t) { const b = atob(t), u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); return u; }
async function sha256hex(u8) {
  if (!(window.crypto && crypto.subtle)) throw new Error('Aquest navegador no permet enviar àudios (cal HTTPS).');
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', u8))].map(x => x.toString(16).padStart(2, '0')).join('');
}
const fmtDur = s => { s = Math.max(0, Math.round(s || 0)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const audMem = new Map();   // only if IndexedDB does not work (private mode...)
const idb = (() => {
  let p; const open = () => p || (p = new Promise((ok, ko) => { const r = indexedDB.open('iaia-audio', 1); r.onupgradeneeded = () => { r.result.createObjectStore('out'); r.result.createObjectStore('cache'); }; r.onsuccess = () => ok(r.result); r.onerror = () => ko(r.error); }));
  const tx = async (st, mode, fn) => { const db = await open(); return new Promise((ok, ko) => { const t = db.transaction(st, mode); const q = fn(t.objectStore(st)); t.oncomplete = () => ok(q && q.result); t.onerror = t.onabort = () => ko(t.error); }); };
  return { get: (s, k) => tx(s, 'readonly', o => o.get(k)), put: (s, k, v) => tx(s, 'readwrite', o => o.put(v, k)), del: (s, k) => tx(s, 'readwrite', o => o.delete(k)), keys: s => tx(s, 'readonly', o => o.getAllKeys()) };
})();
const audBlob = {
  async get(st, k) { try { return (await idb.get(st, k)) || audMem.get(st + k) || null; } catch { return audMem.get(st + k) || null; } },
  async put(st, k, b) { try { await idb.put(st, k, b); audMem.delete(st + k); } catch { audMem.set(st + k, b); } },
  async del(st, k) { audMem.delete(st + k); try { await idb.del(st, k); } catch { } }
};
const saveAudq = () => store.save('audq', S.audq);
function audState(h) {
  if (h.dir === 'out') return 'a_sent';
  if (h.state === 'failed') return 'a_failed';
  if (h.conf === 'confirmed') return 'a_confirmed';                               // the elderly person said they listened to it (it does not mean they understood or did it)
  if (h.state === 'played') return h.conf === 'pending' ? 'a_pendconf' : 'a_played';   // those from before the confirmation are not marked as pending nor confirmed
  return 'a_received';
}
function setLogState(id, mid, st, err) { const l = (S.logs[id] || []).find(x => x.mid === mid); if (l) { l.state = st; l.err = err || ''; saveLogs(); } }

// --- player ---
const AP = { aid: null, el: null, urls: {}, loading: {}, dl: {}, playing() { return !!(this.el && !this.el.paused); } };
const apHint = {};   // aid -> known duration (recorded webm files carry no duration)
function vpHtml(aid, dur) {
  const on = AP.aid === aid && AP.el, cur = on ? AP.el.currentTime : 0, d = dur || (on && isFinite(AP.el.duration) ? AP.el.duration : 0);
  const pct = d ? Math.min(100, cur / d * 100) : 0, playing = on && !AP.el.paused;
  return `<div class="vp" data-vp="${esc(aid)}" data-dur="${d || 0}"><button class="vp-btn" type="button" data-act="aplay" data-aid="${esc(aid)}" aria-label="${playing ? 'Pausa' : 'Reprodueix'}">${AP.loading[aid] ? '…' : playing ? '⏸' : '▶'}</button><div class="vp-bar" role="progressbar" aria-label="Progrés de l’àudio" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"><i style="width:${pct}%"></i></div><span class="vp-t">${fmtDur(cur)} / ${fmtDur(d)}</span></div>`;
}
function audPaint() {
  document.querySelectorAll('.vp[data-vp]').forEach(v => {
    const aid = v.dataset.vp, on = AP.aid === aid && AP.el, d = +v.dataset.dur || (on && isFinite(AP.el.duration) ? AP.el.duration : 0), cur = on ? AP.el.currentTime : 0;
    const pct = d ? Math.min(100, cur / d * 100) : 0, playing = on && !AP.el.paused;
    v.querySelector('.vp-btn').textContent = AP.loading[aid] ? '…' : playing ? '⏸' : '▶';
    v.querySelector('.vp-btn').setAttribute('aria-label', playing ? 'Pausa' : 'Reprodueix');
    v.querySelector('.vp-bar i').style.width = pct + '%';
    v.querySelector('.vp-bar').setAttribute('aria-valuenow', Math.round(pct));
    v.querySelector('.vp-t').textContent = fmtDur(cur) + ' / ' + fmtDur(d);
  });
}
function audStopAll() { if (AP.el) { try { AP.el.pause(); } catch { } } AP.aid = null; AP.el = null; }
function audPlayUrl(aid, url) {   // synchronous: inside the user gesture (iPhone requires it)
  if (AP.el && AP.aid !== aid) { try { AP.el.pause(); } catch { } }
  let el = AP.aid === aid && AP.el;
  if (!el) {
    el = new Audio(); el.preload = 'auto'; el.src = url; AP.el = el; AP.aid = aid;
    ['timeupdate', 'play', 'pause', 'ended', 'loadedmetadata', 'durationchange'].forEach(ev => el.addEventListener(ev, audPaint));
    el.addEventListener('error', () => { toast('No s’ha pogut reproduir l’àudio en aquest navegador.'); audPaint(); });
  }
  if (el.ended) el.currentTime = 0;
  const pr = el.play(); if (pr && pr.catch) pr.catch(() => { toast('Prem ▶ un altre cop per reproduir.'); audPaint(); });
  audPaint();
}
async function audToggle(devId, aid) {
  if (AP.aid === aid && AP.el && !AP.el.paused) { AP.el.pause(); return; }
  if (AP.urls[aid]) return audPlayUrl(aid, AP.urls[aid]);
  if (AP.loading[aid]) return;
  AP.loading[aid] = true; audPaint();
  try {
    let blob = await audBlob.get('cache', aid);
    if (!blob) {
      blob = await (AP.dl[aid] = AP.dl[aid] || S.tr.audGet(devId, aid));
      await audBlob.put('cache', aid, blob);
    }
    AP.urls[aid] = URL.createObjectURL(blob);
  } catch (e) { toast(e.message || 'No s’ha pogut baixar l’àudio.'); }
  finally { delete AP.loading[aid]; delete AP.dl[aid]; }
  if (AP.urls[aid]) audPlayUrl(aid, AP.urls[aid]); else audPaint();
}
async function audWarm(devId) {   // gets ready the audios already on the phone, so the first tap can play without waiting
  for (const m of timeline(devId)) if (m.aud && !AP.urls[m.mid]) { try { const b = await audBlob.get('cache', m.mid); if (b && !AP.urls[m.mid]) AP.urls[m.mid] = URL.createObjectURL(b); } catch { } }
}
async function audGC() {   // deletes from the cache the audios that are no longer in the history or the queue
  try {
    const keep = new Set(); Object.values(S.hist).forEach(l => l.forEach(i => keep.add(i.id))); Object.values(S.logs).forEach(l => l.forEach(i => keep.add(i.mid))); Object.values(S.audq).forEach(l => l.forEach(i => keep.add(i.id)));
    if (!Object.keys(S.hist).length) return;
    for (const k of await idb.keys('cache')) if (!keep.has(k)) { await idb.del('cache', k); if (AP.urls[k] && AP.aid !== k) { URL.revokeObjectURL(AP.urls[k]); delete AP.urls[k]; } }
  } catch { }
}
app.addEventListener('click', e => {   // click on the progress bar = jump to that point
  const bar = e.target.closest('.vp-bar'); if (!bar) return; const v = bar.closest('.vp'), aid = v.dataset.vp;
  if (AP.aid !== aid || !AP.el) return;
  const d = +v.dataset.dur || (isFinite(AP.el.duration) ? AP.el.duration : 0), r = bar.getBoundingClientRect(); if (!d) return;
  AP.el.currentTime = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * d; audPaint();
});

// --- history item ---
function audItemHtml(m, id, lab, cls) {
  const me = (S.settings.name || '').trim(), n = (m.from || '').trim();
  const q = (S.audq[id] || []).find(x => x.id === m.mid);
  const mine = !!q || (S.logs[id] || []).some(l => l.mid === m.mid);
  const dir = m.aud.dir === 'out' ? 'De la IAIA a la família' : (mine || (n && n === me) ? 'Tu' : n ? esc(n) : 'Un familiar') + ' → IAIA';
  const prog = q && q.st === 'sending' && q.prog ? ` · ${q.prog[0]}/${q.prog[1]}` : '';
  const acts = q && q.st === 'failed' ? `<div class="vact"><button class="btn small ghost" type="button" data-act="audretry" data-aid="${esc(m.mid)}">Torna-ho a provar</button><button class="btn small ghost" type="button" data-act="audiscard" data-aid="${esc(m.mid)}">Descarta</button></div>`
    : q ? `<div class="vact"><button class="btn small ghost" type="button" data-act="audiscard" data-aid="${esc(m.mid)}">Cancel·la l’enviament</button></div>` : '';
  const pend = q && q.st === 'pending' && !isOnline(id) ? ' · La IAIA no està connectada: s’enviarà quan torni.' : '';
  return `<li class="aud"><div class="vcell"><div>🎤 Missatge de veu</div><div class="t">${dir}</div>${vpHtml(m.mid, m.aud.dur)}<div class="t">${hhmm(m.t)}${prog}${pend}${m.err ? ' · ' + esc(m.err) : ''}</div>${m.aud.tp ? `<div class="t">Reproduït a les ${hhmm(m.aud.tp * 1000)}${m.aud.tc ? ' · Confirmat a les ' + hhmm(m.aud.tc * 1000) : ''}</div>` : ''}${acts}</div><span class="st ${cls}">${lab}</span></li>`;
}

// --- persistent send queue ---
const audBusy = {};
async function audEnqueue(devId, blob, mime, dur) {
  const id = store.load('audprefix', 'a') + Date.now().toString(36) + uid(), from = S.settings.name || '';
  await audBlob.put('out', id, blob); await audBlob.put('cache', id, blob);
  (S.audq[devId] = S.audq[devId] || []).push({ id, mime, dur, size: blob.size, t: Date.now(), from, st: 'pending' }); saveAudq();
  addLog(devId, { mid: id, text: 'Missatge de veu', t: Date.now(), state: 'a_pending', aud: { dir: 'in', dur }, from });
  refresh(); audFlush(devId);
}
function audFail(devId, e, msg) { e.st = 'failed'; e.err = msg; setLogState(devId, e.id, 'a_failed', msg); saveAudq(); }
async function audDiscard(devId, mid) {
  S.audq[devId] = (S.audq[devId] || []).filter(x => x.id !== mid); saveAudq();
  S.logs[devId] = (S.logs[devId] || []).filter(l => l.mid !== mid); saveLogs();
  await audBlob.del('out', mid); await audBlob.del('cache', mid); if (AP.urls[mid]) { if (AP.aid === mid) audStopAll(); URL.revokeObjectURL(AP.urls[mid]); delete AP.urls[mid]; }
  refresh();
}
async function audFlush(devId) {
  if (audBusy[devId]) return; audBusy[devId] = true;
  try {
    for (const e of (S.audq[devId] || []).slice()) {
      if (e.st === 'failed') continue;
      if (!isOnline(devId) || !S.tr || !S.tr.audSend) break;
      const blob = await audBlob.get('out', e.id);
      if (!blob) { audFail(devId, e, 'L’àudio ja no és al mòbil.'); refresh(); continue; }
      e.st = 'sending'; e.prog = [0, 1]; setLogState(devId, e.id, 'a_sending'); refresh();
      try {
        await S.tr.audSend(devId, e, blob, p => { e.prog = p; refresh(); });
        S.audq[devId] = (S.audq[devId] || []).filter(x => x.id !== e.id); setLogState(devId, e.id, 'a_received'); await audBlob.del('out', e.id);
        saveAudq(); refresh();
      } catch (err) {
        if (err.perm) { audFail(devId, e, err.message); refresh(); continue; }
        e.st = 'pending'; setLogState(devId, e.id, 'a_pending'); saveAudq(); refresh(); break;   // no connection: it stays in the queue
      }
    }
  } finally { audBusy[devId] = false; }
}
const audFlushAll = () => S.devices.forEach(d => audFlush(d.id));

// --- recording ---
const vm = { st: 'idle', msg: '', sid: 0, stream: null, rec: null, chunks: [], t0: 0, tick: null, blob: null, mime: '', dur: 0 };
function vmMime() {
  const safari = isIOS || (/safari/i.test(navigator.userAgent) && !/chrome|chromium|android|edg/i.test(navigator.userAgent));
  const c = safari ? ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm'] : ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'];
  return c.find(t => window.MediaRecorder && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t)) || '';
}
function vmRelease() {
  clearInterval(vm.tick); vm.tick = null;
  if (vm.rec) { vm.rec.ondataavailable = null; vm.rec.onstop = null; try { if (vm.rec.state !== 'inactive') vm.rec.stop(); } catch { } }
  if (vm.stream) vm.stream.getTracks().forEach(t => { try { t.stop(); } catch { } });
  vm.rec = null; vm.stream = null;
}
function vmReset() {
  vmRelease(); vm.sid++; vm.chunks = []; vm.blob = null; vm.msg = '';
  if (AP.urls.prev) { if (AP.aid === 'prev') audStopAll(); URL.revokeObjectURL(AP.urls.prev); delete AP.urls.prev; }
  vm.st = 'idle';
}
function vmAbort() { if (vm.st === 'idle') return; vmReset(); vmUI(); }
function vmSet(st, msg) { vm.st = st; vm.msg = msg || ''; vmUI(); }
function vmUI() {
  const bar = $('#vmbar'), b = $('#vmic'); if (!bar || !b) return;
  const id = pageId(), rec = vm.st === 'rec';
  b.classList.toggle('rec', rec); b.textContent = rec ? '⏹ Atura la gravació' : '🎤 Envia la teva veu';
  bar.hidden = vm.st === 'idle'; bar.classList.toggle('err', vm.st === 'err');
  const off = isOnline(id) ? '' : '<div class="vint">La IAIA no està connectada: es desarà al mòbil i s’enviarà quan torni.</div>';
  let h = '';
  if (vm.st === 'ask') h = `<div class="vtxt"><b>Esperant el permís del micròfon…</b></div><div class="vact"><button class="btn small ghost" type="button" data-act="vmcancel">Cancel·la</button></div>`;
  else if (rec) h = `<div class="vtxt"><span class="rd"></span><b>Gravant…</b> <span id="vmt">${fmtDur((Date.now() - vm.t0) / 1000)}</span> / ${fmtDur(AUD_MAX_S)}</div><div class="vact"><button class="btn small" type="button" data-act="vmtoggle">⏹ Atura</button><button class="btn small ghost" type="button" data-act="vmcancel">Cancel·la</button></div>`;
  else if (vm.st === 'review') h = `<div class="vtxt">🎤 <b>Missatge de veu</b> de ${fmtDur(vm.dur)}. Escolta’l abans d’enviar-lo.</div>${vpHtml('prev', vm.dur)}${off}<div class="vact"><button class="btn small" type="button" data-act="vmsend">📤 Envia</button><button class="btn small ghost" type="button" data-act="vmredo">🎤 Torna a gravar</button><button class="btn small ghost" type="button" data-act="vmcancel">Cancel·la</button></div>`;
  else if (vm.st === 'err') h = `<div class="vtxt">⚠ ${esc(vm.msg)}</div><div class="vact"><button class="btn small ghost" type="button" data-act="vmredo">Torna-ho a provar</button><button class="btn small ghost" type="button" data-act="vmcancel">Tanca</button></div>`;
  bar.innerHTML = h;
}
async function vmStart() {
  if (vm.st === 'ask') return;
  if (voice.st !== 'idle') { voiceAbort(); voiceUI(); }   // dictation and the voice message do not use the microphone at the same time
  audStopAll(); vmReset(); const sid = vm.sid;
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return vmSet('err', 'Aquest navegador no permet gravar àudio aquí (cal una connexió segura HTTPS).');
  if (!window.MediaRecorder) return vmSet('err', 'Aquest navegador no permet gravar àudio. Actualitza’l o prova’n un altre.');
  vmSet('ask');
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } }); }
  catch (e) {
    if (sid !== vm.sid) return;
    return vmSet('err', e && e.name === 'NotFoundError' ? 'No es troba cap micròfon en aquest mòbil.' : e && e.name === 'NotReadableError' ? 'El micròfon està en ús per una altra aplicació.' : 'El navegador no té permís per al micròfon. Activa’l als ajustos del navegador i torna-ho a provar.');
  }
  if (sid !== vm.sid) { stream.getTracks().forEach(t => t.stop()); return; }   // cancelled while the permission was being requested
  const mime = vmMime(); let rec;
  try { rec = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : { audioBitsPerSecond: 32000 }); }
  catch { stream.getTracks().forEach(t => t.stop()); return vmSet('err', 'Aquest navegador no permet gravar àudio.'); }
  vm.stream = stream; vm.rec = rec; vm.chunks = []; vm.mime = (rec.mimeType || mime || 'audio/webm').split(';')[0];
  rec.ondataavailable = ev => { if (ev.data && ev.data.size) vm.chunks.push(ev.data); };
  rec.onerror = () => { if (sid === vm.sid) { vmReset(); vmSet('err', 'S’ha produït un error gravant. Torna-ho a provar.'); } };
  rec.onstop = () => {
    if (sid !== vm.sid) return;
    const dur = (Date.now() - vm.t0) / 1000, blob = new Blob(vm.chunks, { type: vm.mime });
    vmRelease();
    if (dur < AUD_MIN_S || blob.size < 800) return vmSet('err', 'No s’ha detectat cap àudio. Parla a prop del micròfon i torna-ho a provar.');
    vm.blob = blob; vm.dur = Math.min(AUD_MAX_S, dur); AP.urls.prev = URL.createObjectURL(blob);
    vmSet('review');
  };
  vm.t0 = Date.now(); rec.start(1000); vm.st = 'rec'; vmUI();
  vm.tick = setInterval(() => {
    const el = (Date.now() - vm.t0) / 1000, t = $('#vmt'); if (t) t.textContent = fmtDur(el);
    if (el >= AUD_MAX_S) vmStop();   // 60 s limit
  }, 250);
}
function vmStop() { if (vm.st !== 'rec' || !vm.rec) return; clearInterval(vm.tick); vm.tick = null; try { vm.rec.stop(); } catch { vmAbort(); } }
async function vmSend(devId) {
  if (vm.st !== 'review' || !vm.blob) return;
  const blob = vm.blob, mime = vm.mime, dur = vm.dur; vmReset(); vmUI();
  await audEnqueue(devId, blob, mime, dur);
  toast(isOnline(devId) ? 'Enviant el missatge de veu…' : 'Desat al mòbil: s’enviarà quan la IAIA estigui connectada.');
}

/* ---------- startup ---------- */
applyTheme();
useTransport();
render();
setInterval(() => { if (hash() !== 'nuevo' && hash() !== 'ajustes') refresh(); }, 10000);
/* Automatic reload every 5 minutes: picks up the new app version (the service worker is "network first")
   and reconnects to the broker. It only reloads if nobody is using the app: it does not interrupt a call,
   a half-written message or the settings. If it is not the moment, it retries every 30 s. */
const AUTO_RELOAD_MS = 5 * 60 * 1000;
const loadedAt = Date.now();
function idleForReload() {
  if (hash() === 'nuevo' || hash() === 'ajustes') return false;
  if (Object.keys(S.busy).length || Object.keys(S.result).length || $('#ping[data-busy]') || $('dialog[open]') || S.remui) return false;
  if (voice.st === 'rec' || voice.st === 'proc' || vm.st !== 'idle' || AP.playing()) return false;
  const a = document.activeElement;
  if (a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) return false;
  return true;
}
setInterval(() => {
  if (Date.now() - loadedAt >= AUTO_RELOAD_MS && idleForReload()) location.reload();
}, 30000);
if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
  navigator.serviceWorker.register('sw.js').catch(() => { /* in environments without a SW (preview) the app works anyway */ });
}
