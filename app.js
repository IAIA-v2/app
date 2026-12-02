'use strict';
/* Iaia Remoto — prototipo PWA v0.1
   Dos "transportes" con la misma interfaz:
   - Demo: dispositivos simulados en el propio navegador (para probar la interfaz).
   - Mqtt: broker MQTT por WebSocket seguro (wss://) -> puente iaia-bridge.py en la Raspberry. */

const BT_SERVICE = '6e400001-b5a3-f393-e0a9-e50e24dcca9e';   // UUID provisional (hay que definir el definitivo)
const BT_PAIR_CHAR = '6e400002-b5a3-f393-e0a9-e50e24dcca9e';
const CODE_RE = /^IAIA-[A-Z0-9]{4}-[A-Z0-9]{4}$/;
const STALE_MS = 90000;           // sin latido en 90 s => inactivo
const PRESETS = ['Hello World', 'Hola, bon dia!', "És hora de prendre la medicació.", "Truco d'aquí a una estona."];

/* ---------- aspecto (Material You) ---------- */
const SEEDS = { verd: ['Verd', '#316a42'], blau: ['Blau', '#445e91'], lila: ['Lila', '#65558f'], rosa: ['Rosa', '#8d4a5d'], taronja: ['Taronja', '#8b4f26'], turquesa: ['Turquesa', '#006a63'] };
const SCHEMES = [['system', 'Sistema'], ['light', 'Clar'], ['dark', 'Fosc']];
const theme = Object.assign({ seed: 'verd', scheme: 'system' }, (() => { try { return JSON.parse(localStorage.getItem('iaia.theme')) || {}; } catch { return {}; } })());
if (!SEEDS[theme.seed]) theme.seed = 'verd';
if (!SCHEMES.some(x => x[0] === theme.scheme)) theme.scheme = 'system';
function applyTheme() {
  const r = document.documentElement;
  r.dataset.seed = theme.seed;
  if (theme.scheme === 'system') delete r.dataset.scheme; else r.dataset.scheme = theme.scheme;
  const c = getComputedStyle(r).getPropertyValue('--m-surface').trim();   // la barra del navegador/PWA toma el color de la superficie
  const m = document.querySelector('meta[name="theme-color"]'); if (m && c) m.content = c;
}
window.matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', applyTheme);

/* ---------- utilidades ---------- */
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = () => Math.random().toString(36).slice(2, 10);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  load(k, d) { try { const v = JSON.parse(localStorage.getItem('iaia.' + k)); return v ?? d; } catch { return d; } },
  save(k, v) { try { localStorage.setItem('iaia.' + k, JSON.stringify(v)); } catch { /* sin almacenamiento */ } }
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
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('show'), 2600); }

/* ---------- estado ---------- */
const S = {
  devices: store.load('devices', []),                 // [{id, name}]
  hist: store.load('hist', {}),                       // {id: [ítems]} historial común de la Iaia (lo publica la Pi, retenido en iaia/<id>/history)
  logs: store.load('logs', {}),                       // {id: [{mid,text,t,state,err}]}
  settings: Object.assign({ mode: 'demo', url: '', user: '', pass: '', prefix: 'iaia', sound: true, name: '' }, store.load('settings', {})),
  sys: store.load('sys', {}),                         // {id: telemetria de la Pi (temp, ram, disc, serveis); ultimes dades conegudes}
  rem: store.load('rem', {}),                         // {id: {upd, items}} recordatoris reals de la Pi (nomes consulta)
  remq: store.load('remq', {}),                       // {id: [operacions de recordatoris pendents de sincronitzar]} (cua persistent al mòbil)
  remfail: store.load('remfail', {}),                 // {id: [{opid, text, msg}]} operacions que la Iaia ha rebutjat (es mostren fins que l'usuari les tanca)
  remui: null, remdlg: null,                          // formulari obert / diàleg de confirmació (no es desen)
  status: {},                                         // {id: {online, ts}}
  pings: {},                                          // {id: [{t, ms, ok, bus, ver, err}]} (solo en memoria)
  conn: { kind: 'demo', msg: '' },
  add: { step: 1, method: null, code: '', name: 'Iaia', busy: false, err: '', found: '' },
  tr: null
};
const dev = id => S.devices.find(d => d.id === id);
const isOnline = id => { const s = S.status[id]; return !!(s && s.online && Date.now() - s.ts < STALE_MS); };
function setStatus(id, s) { S.status[id] = Object.assign({}, S.status[id], s); refresh(); }
function setConn(kind, msg = '') { S.conn = { kind, msg }; refresh(); }
const saveDevices = () => store.save('devices', S.devices);
const saveLogs = () => store.save('logs', S.logs);

/* ---------- transporte DEMO ---------- */
function demoSpeak(text) {
  if (!S.settings.sound || !('speechSynthesis' in window)) return;
  try {
    const u = new SpeechSynthesisUtterance(text); u.lang = 'ca-ES'; u.rate = .9;
    const v = speechSynthesis.getVoices().find(v => /^ca/i.test(v.lang)); if (v) u.voice = v;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  } catch { /* sin voz */ }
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
    if (!this.isOn(id)) { await sleep(3000); throw new Error('Sense resposta (el dispositiu simulat està apagat).'); }
    await sleep(120 + Math.random() * 300);
    return { ms: Math.round(performance.now() - t0), bus: true, ver: 'demo' };
  }
  async ask(id, text, cb) {   // llamada simulada: dice, escucha y «responde» la persona
    if (!this.isOn(id)) throw new Error('El dispositiu està inactiu.');
    cb('sent'); await sleep(350);
    cb('delivered'); await sleep(900 + text.length * 35);
    cb('spoken'); demoSpeak(text); await sleep(600);
    cb('listening'); await sleep(2200);
    if (!this.isOn(id)) throw new Error('El dispositiu es va desconnectar mentre escoltava.');
    return { text: 'Sí, estic bé, gràcies. I tu?' };
  }
  async send(id, text, cb) {
    if (!this.isOn(id)) throw new Error('El dispositiu està inactiu.');
    cb('sent'); await sleep(350);
    cb('delivered'); await sleep(900 + text.length * 35);
    if (!this.isOn(id)) throw new Error('El dispositiu es va desconnectar abans de parlar.');
    cb('said'); demoSpeak(text);
  }
}

/* ---------- transporte MQTT (real) ---------- */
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
  constructor() { this.c = null; this.pending = new Map(); this.connected = false; }
  get p() { return S.settings.prefix || 'iaia'; }
  async start() {
    this.stop(); setConn('off', 'Conectando…');
    const s = S.settings;
    const okUrl = /^wss:\/\//i.test(s.url) || (/^ws:\/\//i.test(s.url) && location.protocol === 'http:');
    if (!okUrl) { setConn('err', location.protocol === 'http:' ? 'Indica una URL ws:// o wss:// del broker (Configuració).' : 'Indica una URL wss:// del broker (Configuració). ws:// només serveix quan l’app s’obre per http (proves a la xarxa local).'); return; }
    try { await loadMqttLib(); } catch (e) { setConn('err', e.message); return; }
    this.c = window.mqtt.connect(s.url, { username: s.user || undefined, password: s.pass || undefined,
      clientId: 'iaia-pwa-' + uid(), reconnectPeriod: 3000, connectTimeout: 8000, clean: true });
    this.c.on('connect', () => { this.connected = true; setConn('ok'); S.devices.forEach(d => this.watch(d.id)); setTimeout(remFlushAll, 1500); });
    this.c.on('close', () => { this.connected = false; setConn('off', 'Sense connexió amb el broker'); });
    this.c.on('error', e => setConn('err', e.message || 'Error de connexió'));
    this.c.on('message', (topic, payload) => this.onMsg(topic, payload));
  }
  stop() { if (this.c) { try { this.c.end(true); } catch { } this.c = null; } this.connected = false; }
  watch(id) { if (this.c && this.connected) this.c.subscribe([`${this.p}/${id}/status`, `${this.p}/${id}/ack`, `${this.p}/${id}/messages`, `${this.p}/${id}/history`], { qos: 1 }); }
  unwatch(id) { if (this.c) this.c.unsubscribe([`${this.p}/${id}/status`, `${this.p}/${id}/ack`, `${this.p}/${id}/messages`, `${this.p}/${id}/history`]); }
  onMsg(topic, payload) {
    let j; try { j = JSON.parse(payload.toString()); } catch { return; }
    const [, id, kind] = topic.split('/');
    if (kind === 'status') {
      const o = { online: !!j.online, ts: j.ts ? j.ts * 1000 : Date.now() };
      if (j.sys && typeof j.sys === 'object') { S.sys[id] = j.sys; store.save('sys', S.sys); }   // el «offline» del Last Will no porta dades: es conserven les últimes
      setStatus(id, o);
      if (o.online) remFlush(id);
    }
    if (kind === 'ack' && this.pending.has(j.id)) this.pending.get(j.id)(j);
    if (kind === 'history' && Array.isArray(j.items)) {        // historial común (retenido): lo ven todos los familiares con esta Iaia
      S.hist[id] = j.items.filter(i => i && i.id && typeof i.text === 'string');
      store.save('hist', S.hist);
      if (j.sys && j.sys.ts && (!S.sys[id] || j.sys.ts > (S.sys[id].ts || 0))) { S.sys[id] = j.sys; store.save('sys', S.sys); }
      if (j.reminders && Array.isArray(j.reminders.items)) { S.rem[id] = j.reminders; store.save('rem', S.rem); }
      refresh();
    }
    if (kind === 'messages' && j.id && typeof j.text === 'string' && j.text.trim()) {   // mensaje que la persona mayor envía por iniciativa propia
      // confirmación de recepción: la Iaia solo da el mensaje por entregado cuando la app lo confirma (se envía siempre, también si es un duplicado)
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: j.id, type: 'msg_ack', ts: Math.floor(Date.now() / 1000) }), { qos: 1 });
      const logs = S.logs[id] || [];
      if (logs.some(e => e.mid === j.id)) return;                                        // ya mostrado (reentrega QoS 1)
      const cat = AVIS[j.category] ? j.category : '';       // avís automàtic (issue #9): temporitzador, recordatori o alerta del sistema
      addLog(id, { mid: j.id, text: j.text, t: j.ts ? j.ts * 1000 : Date.now(), state: cat ? 'alert' : 'incoming', source: j.source || '', cat });
      toast(cat ? AVIS[cat][0] + ' ' + (j.title ? j.title + ': ' : '') + j.text.slice(0, 80) : 'Missatge de la Iaia: ' + j.text.slice(0, 80));
      refresh();
    }
  }
  remSend(id, op) {   // envia una operació de recordatoris i espera la confirmació de la Iaia (ack stage «rem»)
    if (!this.connected) return Promise.reject(new Error('offline'));
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(op.id); rej(new Error('timeout')); }, 12000);
      this.pending.set(op.id, j => { if (j.stage !== 'rem') return; clearTimeout(to); this.pending.delete(op.id); res(j); });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify(Object.assign({}, op, { type: 'rem', ts: Math.floor(Date.now() / 1000), from: S.settings.name || '' })), { qos: 1 });
    });
  }
  async pair(code) {
    if (!CODE_RE.test(code)) throw new Error('El codi no és vàlid. Té el format IAIA-XXXX-XXXX.');
    return { id: code };   // v0.1: el código es el identificador. En producción: canjearlo en la nube por credenciales propias.
  }
  ask(id, text, cb, mid0) {   // llamada: Iaia dice el texto, escucha una respuesta y la devuelve
    if (!this.connected) return Promise.reject(new Error('Sense connexió amb el broker.'));
    if (!isOnline(id)) return Promise.reject(new Error('El dispositiu està inactiu.'));
    const mid = mid0 || uid();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('La trucada no ha acabat a temps.')); }, 150000);
      this.pending.set(mid, j => {
        if (j.stage === 'received') return cb('delivered');
        if (j.stage === 'said') return cb('spoken');
        if (j.stage === 'listening') return cb('listening');
        if (j.stage !== 'reply') return;
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok) res({ text: String(j.text || '') }); else rej(new Error(j.error || 'Error al dispositiu.'));
      });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: mid, type: 'ask', text, from: S.settings.name || undefined, ts: Math.floor(Date.now() / 1000) }),
        { qos: 1 }, err => { if (err) { clearTimeout(to); this.pending.delete(mid); rej(err); } else cb('sent'); });
    });
  }
  ping(id) {   // ping/pong: la Iaia contesta al instante, sin hablar. No exige que figure como activa.
    if (!this.connected) return Promise.reject(new Error('Sense connexió amb el broker.'));
    const mid = uid(), t0 = performance.now();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('Sense resposta en 8 segons.')); }, 8000);
      this.pending.set(mid, j => {
        if (j.stage !== 'pong') return;
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok === false) rej(new Error(j.error || 'Error al dispositiu.'));
        else res({ ms: Math.round(performance.now() - t0), bus: j.bus !== false, ver: j.ver || '' });
      });
      this.c.publish(`${this.p}/${id}/cmd`, JSON.stringify({ id: mid, type: 'ping', ts: Math.floor(Date.now() / 1000) }),
        { qos: 1 }, err => { if (err) { clearTimeout(to); this.pending.delete(mid); rej(err); } });
    });
  }
  send(id, text, cb, mid0) {
    if (!this.connected) return Promise.reject(new Error('Sense connexió amb el broker.'));
    if (!isOnline(id)) return Promise.reject(new Error('El dispositiu està inactiu.'));
    const mid = mid0 || uid();
    return new Promise((res, rej) => {
      const to = setTimeout(() => { this.pending.delete(mid); rej(new Error('El dispositiu no ha confirmat a temps.')); }, 45000);
      this.pending.set(mid, j => {
        if (j.stage === 'received') return cb('delivered');
        clearTimeout(to); this.pending.delete(mid);
        if (j.ok) { cb('said'); res(); } else rej(new Error(j.error || 'Error al dispositiu.'));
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

/* ---------- vistas ---------- */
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
  const { kind, msg } = S.conn;
  if (kind === 'demo') return '<span class="badge demo">Mode demo</span>';
  if (kind === 'ok') return '<span class="badge ok">Connectat</span>';
  return `<span class="badge ${kind}" title="${esc(msg)}">${kind === 'err' ? 'Error' : 'Sense connexió'}</span>`;
}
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
  const on = S.devices.filter(d => isOnline(d.id)).length;
  const cards = S.devices.map(d => {
    const o = isOnline(d.id), st = S.status[d.id];
    return `<a class="card ${o ? 'on' : ''}" href="#d-${esc(d.id)}">
      <div class="ico">🗣️</div>
      <div class="meta"><div class="name">${esc(d.name)}</div><div class="small">${o ? 'Darrera senyal ' + ago(st.ts) : 'Vist ' + ago(st && st.ts)}</div></div>
      <span class="pill ${o ? 'on' : 'off'}"><i class="dot"></i>${o ? 'Actiu' : 'Inactiu'}</span></a>`;
  }).join('');
  const empty = `<div class="empty"><div class="big">🔌</div><h2 style="margin:6px 0">Encara no tens dispositius</h2>
    <p>Endolla la Iaia i afegeix-la amb el codi de la seva etiqueta o per Bluetooth.</p>
    <a class="btn" href="#nuevo">Afegeix la meva primera Iaia</a></div>`;
  return `<header class="top"><div><h1>Iaia</h1><p class="sub">${S.devices.length ? `${on} de ${S.devices.length} actius` : 'Control remot'}</p></div>${connBadge()}</header>
    ${installBanner()}${S.devices.length ? cards : empty}`;
}

function stateLabel(st) {
  return { sending: ['Enviant…', 'wait'], sent: ['Enviat', 'wait'], delivered: ['Rebut', 'wait'], said: ['✓ Dit', 'ok'], spoken: ['Dit', 'wait'], listening: ['👂 Escoltant…', 'wait'], replied: ['💬 Ha respost', 'ok'], incoming: ['💌 De la Iaia', 'ok'], alert: ['', ''], noreply: ['Sense resposta', 'fail'], failed: ['✗ Ha fallat', 'fail'] }[st] || ['', ''];
}
const AVIS = { timer: ['⏰', 'Temporitzador'], reminder: ['📅', 'Recordatori'], system: ['⚠️', 'Alerta del sistema'] };   // avisos automàtics de la Iaia
const HIST_TTL_MS = 7 * 86400000, HIST_MAX = 30;   // últimos 30 mensajes, caducidad de 7 días
function histState(h) {
  if (h.kind === 'voluntary') return 'incoming';
  if (h.kind === 'alert') return 'alert';
  if (h.kind === 'call') return { replied: 'replied', noreply: 'noreply', failed: 'failed' }[h.state] || 'delivered';
  return { said: 'said', failed: 'failed' }[h.state] || 'delivered';
}
// Historial del grupo familiar de esta Iaia: el que publica la Pi + lo que este móvil tiene en curso (se unen por id)
function timeline(id) {
  const now = Date.now(), by = new Map(), FINAL = ['replied', 'noreply', 'failed', 'said', 'incoming', 'alert'];
  (S.hist[id] || []).forEach(h => by.set(h.id, { mid: h.id, text: h.text, t: (h.t || 0) * 1000, state: histState(h), ask: h.kind === 'call', reply: h.reply, err: h.err, source: h.source || '', from: h.from || '', cat: h.category || '' }));
  (S.logs[id] || []).forEach(l => { const o = by.get(l.mid); if (!o) by.set(l.mid, l); else if (!FINAL.includes(l.state)) o.state = l.state; });
  return [...by.values()].filter(e => e.cat !== 'system' && e.cat !== 'reminder' && now - e.t < HIST_TTL_MS).sort((a, b) => b.t - a.t).slice(0, HIST_MAX);
}
function whoHtml(m) {
  if (m.source === 'iaia_voluntary' || m.source === 'iaia_alert') return '';
  const n = (m.from || '').trim();
  return n ? '👤 ' + esc(n === (S.settings.name || '').trim() ? 'Tu' : n) + ' · ' : '';
}
function logHtml(id) {
  const l = timeline(id);
  if (!l.length) return '<p class="hint">Encara no hi ha missatges de la família amb aquesta Iaia.</p>';
  return `<ul class="log">${l.map(m => { const [lab, cls] = stateLabel(m.state);
    const av = AVIS[m.cat];
    return `<li${av ? ` class="avis avis-${m.cat}"` : ''}><div>${m.source === 'iaia_voluntary' ? '<div class="t">Missatge enviat voluntàriament des d\'IAIA</div>' : ''}${av ? `<div class="t av">${av[0]} ${av[1]}</div>` : ''}<div>${m.ask ? '📞 ' : ''}${esc(m.text)}</div><div class="t">${whoHtml(m)}${hhmm(m.t)}${m.err ? ' · ' + esc(m.err) : ''}</div>${m.reply ? `<div class="reply">${esc(m.reply)}</div>` : ''}</div><span class="st ${cls}">${lab}</span></li>`; }).join('')}</ul>`;
}
function pingHtml(id) {
  const l = (S.pings[id] || []).slice(0, 5);
  if (!l.length) return '';
  return `<ul class="log" style="margin-top:10px">${l.map(r => r.wait
    ? `<li><div><div>Esperando el pong…</div><div class="t">${hhmm(r.t)}</div></div><span class="st wait">…</span></li>`
    : r.ok
      ? `<li><div><div>Pong en ${r.ms} ms</div><div class="t">${hhmm(r.t)}${r.ver ? ' · versió ' + esc(r.ver) : ''}${r.bus ? '' : ' · OVOS no respon'}</div></div><span class="st ${r.bus ? 'ok' : 'fail'}">${r.bus ? '✓ Pong' : '! Sense OVOS'}</span></li>`
      : `<li><div><div>Sense pong</div><div class="t">${hhmm(r.t)} · ${esc(r.err)}</div></div><span class="st fail">✗ Ha fallat</span></li>`).join('')}</ul>`;
}
function statusHtml(d) {
  const o = isOnline(d.id), st = S.status[d.id];
  return `<span class="pill ${o ? 'on' : 'off'}"><i class="dot"></i>${o ? 'Actiu' : 'Inactiu'}</span><div class="small sub" style="text-align:right;margin-top:6px">${o ? 'Senyal ' + ago(st.ts) : 'Vist ' + ago(st && st.ts)}</div>`;
}
function vDev(d) {
  const o = isOnline(d.id);
  return `<a class="back" href="#inicio">‹ Els meus dispositius</a>
    <div class="devgrid"><div class="col">
    <div class="panel hero"><div><div class="name" id="dname">${esc(d.name)}</div><div class="sub">${esc(d.id)}</div></div><div id="dst">${statusHtml(d)}</div></div>
    <div class="tiles" id="tiles">${tilesHtml(d.id)}</div>
    <div class="panel"><div class="row"><div><div style="font-weight:600">Comprova la connexió</div><div class="hint" style="margin:2px 0 0">Envia un ping i espera el pong de la Iaia. No parla.</div></div>
      <button class="btn small ghost" id="ping" data-act="ping">📡 Ping</button></div>
      <div id="pingres">${pingHtml(d.id)}</div></div>
    <div class="panel"><label for="msg" style="margin-top:0">Missatge perquè ho digui en veu alta</label>
      <div class="msgbox"><textarea id="msg" maxlength="300">Hello World</textarea>
        <button class="mic" id="mic" data-act="vtoggle" type="button" aria-label="Dicta el missatge amb la veu" title="Dicta el missatge amb la veu"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button></div>
      <div class="vbar" id="vbar" hidden aria-live="polite"></div>
      <div class="row"><span class="hint" style="margin:0">Ho dirà amb la veu de la Iaia, tal com ho escriguis. Millor en català.</span><span class="count" id="cnt">11/300</span></div>
      <div class="chips">${PRESETS.map(p => `<button class="chip" data-act="preset" data-t="${esc(p)}">${esc(p)}</button>`).join('')}</div>
      <button class="btn block" id="call" data-act="call" ${o ? '' : 'disabled'}>📞 Truca i espera resposta</button>
      <button class="btn block ghost" id="send" data-act="send" style="margin-top:8px" ${o ? '' : 'disabled'}>🔊 Només que ho digui</button>
      <p class="hint" style="margin-top:8px">«Truca»: la Iaia diu el missatge, escolta la resposta de la persona i te l’envia.</p>
      <p class="hint">${S.settings.name ? 'Enviaràs com a <b>' + esc(S.settings.name) + '</b>.' : 'Posa el teu nom a <a href="#ajustes">Configuració</a> perquè la teva família sàpiga qui escriu.'}</p>
      <p class="hint" id="sendhint">${o ? '' : 'Inactiva: no es pot enviar fins que torni a connectar-se.'}</p></div>
    </div><div class="col">
    <h2 style="margin-top:0">Missatges recents</h2><p class="hint" style="margin:0 0 6px">Tots els familiars amb aquesta Iaia veuen els mateixos missatges (últims 30, 7 dies).</p><div class="panel" id="log">${logHtml(d.id)}</div>
    <h2>Dispositiu</h2><div class="panel">
      <label for="rn" style="margin-top:0">Nom</label>
      <div class="row"><input type="text" id="rn" value="${esc(d.name)}" maxlength="30"><button class="btn small ghost" data-act="rename">Desa</button></div>
      <div style="margin-top:14px"><button class="btn small danger" data-act="del">Elimina el dispositiu</button></div></div>
    </div></div>`;
}

/* ---------- Estat del sistema i Recordatoris (apartats nous) ---------- */
const SVC_NAMES = { 'ovos-messagebus': 'Bus de missatges', 'ovos-skills': 'Habilitats (skills)', 'ovos-listener': 'Reconeixement de veu', 'ovos-audio': 'Síntesi de veu i àudio', 'ovos-phal': 'Maquinari (PHAL)' };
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
const sysFresh = id => { const sy = S.sys[id]; return !!(sy && isOnline(id) && Date.now() - sy.ts * 1000 < STALE_MS * 2); };
const MAD = { timeZone: 'Europe/Madrid' };
const madDay = d => d.toLocaleDateString('sv-SE', MAD);
const dayName = (d, dp) => { const t = madDay(new Date()), m = madDay(new Date(Date.now() + 86400000)); const n = dp === t ? 'Avui' : dp === m ? 'Demà' : d.toLocaleDateString('ca', { weekday: 'long', day: 'numeric', month: 'long' }); return n.charAt(0).toUpperCase() + n.slice(1); };
function dtCa(iso) {   // sempre a l'hora de Madrid, que és la de la Iaia
  const d = new Date(iso); if (isNaN(d)) return '';
  return dayName(d, madDay(d)) + ' · ' + d.toLocaleTimeString('ca', Object.assign({ hour: '2-digit', minute: '2-digit' }, MAD));
}
const hhmmCa = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleTimeString('ca', Object.assign({ hour: '2-digit', minute: '2-digit' }, MAD)); };
const dtLocalCa = ls => { const [dp, tp] = ls.split('T'); return dayName(new Date(dp + 'T12:00:00'), dp) + ' · ' + tp; };   // «YYYY-MM-DDTHH:MM», ja en hora de Madrid
const nowMad = () => new Date().toLocaleString('sv-SE', MAD).replace(' ', 'T').slice(0, 16);   // «YYYY-MM-DDTHH:MM» ara a Madrid
function tilesHtml(id) {
  const sy = S.sys[id], L = sysLevels(sy), w = L ? worst(Object.values(L)) : null, fresh = sysFresh(id);
  const sline = !sy ? 'Encara sense dades' : (typeof sy.temp === 'number' ? sy.temp.toFixed(0) + ' °C · ' : '') + (w === 'ok' ? 'tot correcte' : w === 'warn' ? 'cal vigilar-ho' : 'hi ha errors') + (fresh ? '' : ' · no actualitzat');
  const rm = S.rem[id], pend = rm ? rm.items.filter(i => i.state === 'pending').length : null;
  const rline = rm ? (pend ? `${pend} ${pend === 1 ? 'pendent' : 'pendents'}` : 'Cap pendent') : 'Encara sense dades';
  return `<a class="card tile" href="#s-${esc(id)}"><div class="ico">🩺</div><div class="meta"><div class="name">Estat del sistema</div><div class="small ${w ? 'lv-' + w : ''}">${w ? LV[w][0] + ' ' : ''}${esc(sline)}</div></div><span class="chev">›</span></a>
    <a class="card tile" href="#r-${esc(id)}"><div class="ico">📅</div><div class="meta"><div class="name">Recordatoris</div><div class="small">${esc(rline)}</div></div><span class="chev">›</span></a>`;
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
  const sy = S.sys[d.id], L = sysLevels(sy), o = isOnline(d.id), fresh = sysFresh(d.id);
  const back = `<a class="back" href="#d-${esc(d.id)}">‹ ${esc(d.name)}</a>`;
  const head = `<header class="top"><div><h1>Estat del sistema</h1><p class="sub">${esc(d.name)} · ${esc(d.id)}</p></div><span class="pill ${o ? 'on' : 'off'}"><i class="dot"></i>${o ? 'Actiu' : 'Inactiu'}</span></header>`;
  const al = sysAlerts(d.id);
  const alerts = `<h2>Alertes i errors importants</h2><div class="panel">${al.length ? `<ul class="log">${al.map(a => `<li class="avis avis-system"><div><div class="t av">⚠️ Alerta del sistema</div><div>${esc(a.text.replace(/^Alerta del sistema:\s*/, '').replace(/^./, c => c.toUpperCase()))}</div><div class="t">${esc(dtCa(new Date(a.t).toISOString()))}</div></div></li>`).join('')}</ul>` : '<p class="hint" style="margin:0">Cap alerta tècnica recent.</p>'}</div>`;
  if (!sy) return `${back}${head}<div class="empty"><div class="big">🩺</div><p>Encara no hi ha dades d’aquesta Iaia. Apareixeran quan estigui connectada.</p></div>${alerts}`;
  const stale = fresh ? '' : `<div class="stale">⚠ ${o ? 'Dades antigues' : 'La Iaia està desconnectada'}: es mostren les últimes dades disponibles, <b>no actualitzades</b> (${esc(ago(sy.ts * 1000))}).</div>`;
  const m = [];
  if (typeof sy.temp === 'number') m.push(metricHtml('🌡️ Temperatura', sy.temp.toFixed(1).replace('.', ',') + ' °C', 'Avís a partir de 70 °C; error a 80 °C', L.temp, sy.temp));
  if (sy.ram) { const p = 100 * sy.ram.used / sy.ram.total; m.push(metricHtml('🧠 Memòria RAM', Math.round(p) + ' % en ús', `${fmtB(sy.ram.used)} usats · ${fmtB(sy.ram.total - sy.ram.used)} lliures de ${fmtB(sy.ram.total)}`, L.ram, p)); }
  if (sy.disk) { const p = 100 * sy.disk.used / sy.disk.total; m.push(metricHtml('💾 Emmagatzematge', Math.round(p) + ' % ple', `${fmtB(sy.disk.used)} usats · ${fmtB(sy.disk.total - sy.disk.used)} lliures de ${fmtB(sy.disk.total)}`, L.disk, p)); }
  const svc = sy.svc ? `<h2>Serveis d’OVOS</h2><div class="panel"><ul class="log">${Object.entries(sy.svc).map(([k, v]) => { const lv = v === false ? 'err' : 'ok'; return `<li><div><div>${esc(SVC_NAMES[k] || k)}</div><div class="t">${esc(k)}</div></div><span class="st ${lv === 'ok' ? 'ok' : 'fail'}">${v === false ? '✕ Aturat' : '✓ En marxa'}</span></li>`; }).join('')}</ul></div>` : '';
  return `${back}${head}${stale}
    <div class="sysgrid">${m.join('')}</div>
    <p class="hint upd">Última actualització: <b>${esc(new Date(sy.ts * 1000).toLocaleString('ca', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }))}</b> (${esc(ago(sy.ts * 1000))})${sy.up ? ' · encesa fa ' + esc(fmtUp(sy.up)) : ''}${fresh ? ' · s’actualitza sola cada 30 s' : ''}</p>
    <div class="twocol"><div>${svc}</div><div>${alerts}</div></div>`;
}
/* ---------- Recordatoris: gestió completa (crear, editar, activar/desactivar, cancel·lar) ----------
   Les operacions es posen a una cua persistent del mòbil i s'envien a la Iaia (cmd {type:'rem'}). Un recordatori no
   surt com a confirmat fins que la Iaia el desa i la llista confirmada torna per MQTT: mentrestant diu «Pendent de sincronització». */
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
const remBusy = {};
async function remFlush(id) {
  if (remBusy[id]) return; remBusy[id] = true;
  try {
    while ((S.remq[id] || []).length && isOnline(id) && S.tr && S.tr.remSend) {
      const op = S.remq[id][0]; let j;
      try { j = await S.tr.remSend(id, op); } catch { break; }       // sense connexió o sense resposta: es queda a la cua
      if (!j.ok && j.error === 'no_disponible') break;               // la Iaia no pot desar-ho ara: es tornarà a provar
      S.remq[id].shift();
      if (!j.ok) (S.remfail[id] = S.remfail[id] || []).push({ opid: op.id, text: op.label || '', msg: j.msg || 'La Iaia no ha pogut fer el canvi.', code: j.error });
      saveRemq(); refresh();
    }
  } finally { remBusy[id] = false; }
}
const remFlushAll = () => S.devices.forEach(d => remFlush(d.id));
setInterval(remFlushAll, 10000);
const SONS = [['defecte', 'So per defecte'], ['campana', 'Campana'], ['suau', 'Suau'], ['digital', 'Digital'], ['melodia', 'Melodia'], ['alerta', 'Alerta']];
const PRIOS = [['normal', 'Normal', 5, 20], ['important', 'Important', 3, 15], ['molt', 'Molt important', 1, 5], ['no', 'No important']];   // valor, text, avís cada (min), límit (min)
const prioTxt = v => (PRIOS.find(p => p[0] === v) || PRIOS[0])[1];
const prioHint = v => { const p = PRIOS.find(x => x[0] === v) || PRIOS[0]; if (p[0] === 'no') return 'La Iaia ho diu només el dia i l’hora programats, una sola vegada, i no ho repeteix ni avisa els familiars.'; return `Si no confirmes, la Iaia repeteix l’avís cada ${p[2]} ${p[2] === 1 ? 'minut' : 'minuts'} i, passats ${p[3]} minuts, avisa els familiars.`; };
let soAudio = null;
function soPlay(id) {   // vista prèvia al mòbil/ordinador; el so real el reprodueix la Iaia
  try { if (soAudio) soAudio.pause(); soAudio = new Audio('so/' + id + '.wav'); const p = soAudio.play(); if (p && p.catch) p.catch(() => toast('No s’ha pogut reproduir el so.')); } catch (e) { toast('No s’ha pogut reproduir el so.'); }
}
function formFrom(it) {
  const f = { reason: '', date: '', time: '09:00', freq: 'once', interval: 1, unit: 'days', days: [], hasEnd: false, until: '', snd: 'defecte', prio: 'normal' };
  if (it) {
    const st = (it.start || it.when || '').slice(0, 16), r = it.rep || { freq: 'once' };
    Object.assign(f, { reason: it.reason || '', date: st.slice(0, 10), time: st.slice(11, 16), freq: r.freq || 'once', interval: r.interval || 1, unit: r.unit || 'days', days: (r.days || []).slice(), hasEnd: !!r.until, until: r.until || '', snd: SONS.some(x => x[0] === it.snd) ? it.snd : 'defecte', prio: PRIOS.some(p => p[0] === it.prio) ? it.prio : 'normal' });
  } else { const n = nowMad(); f.date = n.slice(0, 10); }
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
  return `<form class="panel remform" data-rem="form" autocomplete="off" onsubmit="return false">
    <h2 style="margin:0 0 8px">${ed ? 'Edita el recordatori' : 'Nou recordatori'}</h2>
    <label for="rf-reason" style="margin-top:6px">Motiu (opcional)</label>
    <input type="text" id="rf-reason" data-rf="reason" maxlength="200" value="${esc(f.reason)}" placeholder="Per exemple: Visita al metge">
    <div class="two"><div><label for="rf-date">Data d’inici</label><input type="date" id="rf-date" data-rf="date" value="${esc(f.date)}" min="${esc(nowMad().slice(0, 10))}"></div>
      <div><label for="rf-time">Hora</label><input type="time" id="rf-time" data-rf="time" value="${esc(f.time)}"></div></div>
    <label for="rf-freq">Repetició</label>
    <select id="rf-freq" data-rf="freq">${REPS.map(([v, t]) => opt(v, t, f.freq)).join('')}</select>
    ${f.freq === 'custom' ? `<div class="two"><div><label for="rf-int">Cada</label><input type="number" id="rf-int" data-rf="interval" min="1" max="365" inputmode="numeric" value="${esc(f.interval)}"></div>
      <div><label for="rf-unit">&nbsp;</label><select id="rf-unit" data-rf="unit">${opt('days', 'dies', f.unit)}${opt('weeks', 'setmanes', f.unit)}${opt('months', 'mesos', f.unit)}</select></div></div>
      ${f.unit === 'weeks' ? `<label>Dies de la setmana <span class="hint" style="margin:0">(si no en tries cap, el de la data d’inici)</span></label><div class="chips" role="group" aria-label="Dies de la setmana">${DAYS.map((d, i) => `<button type="button" class="chip daychip ${f.days.includes(i) ? 'on' : ''}" data-act="rday" data-d="${i}" aria-pressed="${f.days.includes(i)}">${d}</button>`).join('')}</div>` : ''}` : ''}
    ${f.freq !== 'once' ? `<label>Final de la repetició</label><div class="seg" role="group"><button type="button" data-act="rend" data-v="0" class="${f.hasEnd ? '' : 'act'}">Sense final</button><button type="button" data-act="rend" data-v="1" class="${f.hasEnd ? 'act' : ''}">Fins al dia</button></div>
      ${f.hasEnd ? `<label for="rf-until">Última data</label><input type="date" id="rf-until" data-rf="until" value="${esc(f.until)}" min="${esc(f.date)}">` : ''}` : ''}
    <label for="rf-snd">So del recordatori</label>
    <div class="two"><div><select id="rf-snd" data-rf="snd">${SONS.map(([v, t]) => opt(v, t, f.snd)).join('')}</select></div><div><button type="button" class="btn small ghost" style="width:100%" data-act="sopreview">▶ Escolta</button></div></div>
    <label for="rf-prio">Importància del recordatori</label>
    <select id="rf-prio" data-rf="prio">${PRIOS.map(([v, t]) => opt(v, t, f.prio)).join('')}</select>
    <p class="hint" style="margin-top:6px">${esc(prioHint(f.prio))}</p>
    ${u.err ? `<p class="formerr" role="alert">${esc(u.err)}</p>` : ''}
    <div class="formbtns"><button type="button" class="btn" data-act="remsave">Desa el recordatori</button><button type="button" class="btn ghost" data-act="remformno">Cancel·la</button></div>
    <p class="hint" style="margin-top:10px">Hora de Madrid. ${S.remui.offline ? '' : ''}Si la Iaia està desconnectada, es desarà al mòbil i s’enviarà quan torni a connectar-se.</p></form>`;
}
function remDlgHtml(id) {
  const g = S.remdlg, it = ((S.rem[id] || {}).items || []).find(i => i.id === g.rid); if (!it) return '';
  const rec = it.rep && it.rep.freq && it.rep.freq !== 'once', name = it.reason ? `«${esc(it.reason)}»` : 'sense motiu';
  return `<div class="modal" role="dialog" aria-modal="true" aria-labelledby="dlgt"><div class="dlg">
    <h3 id="dlgt">Cancel·lar el recordatori</h3>
    <p>${rec ? `Aquest recordatori ${name} es repeteix (${esc(repText(it.rep))}). Què vols cancel·lar?` : `Segur que vols cancel·lar definitivament el recordatori ${name} del ${esc(dtCa(it.when))}?`}</p>
    <div class="dlgbtns">${rec ? `<button class="btn" data-act="remdlgok" data-scope="one">Només la propera aparició</button><button class="btn danger" data-act="remdlgok" data-scope="all">Tota la repetició</button>` : `<button class="btn danger" data-act="remdlgok" data-scope="all">Sí, cancel·la’l</button>`}<button class="btn ghost" data-act="remdlgno">Enrere</button></div></div></div>`;
}
function remItemHtml(i, id, q) {
  const mine = q.filter(o => o.rid === i.id), sync = mine.length > 0, off = i.enabled === false;
  const rep = repText(i.rep), recurrent = i.rep && i.rep.freq && i.rep.freq !== 'once';
  const badges = `${off ? '<span class="bdg off">⏸ Desactivat</span>' : ''}${sync ? '<span class="bdg sync">↻ Pendent de sincronització</span>' : ''}`;
  return `<li class="remit ${off ? 'is-off' : ''}"><div class="remtop"><div><div class="t av">${esc(dtCa(i.when))}${recurrent ? ' · ↻' : ''}</div>
    <div>${i.reason ? esc(i.reason.charAt(0).toUpperCase() + i.reason.slice(1)) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div>
    <div class="t">${esc(rep)} · Importància: ${esc(prioTxt(i.prio))}</div>${badges ? `<div class="bdgs">${badges}</div>` : ''}</div></div>
    <div class="remact"><label class="sw2"><input type="checkbox" class="tog" data-act="remtoggle" data-rid="${esc(i.id)}" ${off ? '' : 'checked'} ${sync ? 'disabled' : ''} aria-label="Activat"><span>Activat</span></label>
      <button class="btn small ghost" data-act="remedit" data-rid="${esc(i.id)}" ${sync ? 'disabled' : ''}>Edita</button>
      <button class="btn small danger" data-act="remcancel" data-rid="${esc(i.id)}" ${sync ? 'disabled' : ''}>Cancel·la</button></div></li>`;
}
function vRem(d) {
  const rm = S.rem[d.id], o = isOnline(d.id), q = S.remq[d.id] || [], fails = S.remfail[d.id] || [];
  const back = `<a class="back" href="#d-${esc(d.id)}">‹ ${esc(d.name)}</a>`;
  const head = `<header class="top"><div><h1>Recordatoris</h1><p class="sub">${esc(d.name)}</p></div><div class="topact"><span class="pill ${o ? 'on' : 'off'}"><i class="dot"></i>${o ? 'Actiu' : 'Inactiu'}</span><button class="plus" data-act="remnew" aria-label="Nou recordatori" title="Nou recordatori"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button></div></header>`;
  const failH = fails.length ? `<div class="stale">${fails.map(f => `<div class="failrow"><span>✕ ${f.text ? `<b>${esc(f.text)}</b>: ` : ''}${esc(f.msg)}</span><button class="chip" data-act="remdismiss" data-opid="${esc(f.opid)}" aria-label="Tanca l’avís">×</button></div>`).join('')}</div>` : '';
  const offline = o ? '' : `<div class="stale">⚠ La Iaia està desconnectada${rm ? ` (última llista ${esc(ago(rm.upd * 1000))})` : ''}. Pots crear, editar o cancel·lar: els canvis es guarden al mòbil i s’envien quan torni a connectar-se.</div>`;
  const form = S.remui ? remFormHtml(d.id) : '';
  const dlg = S.remdlg ? remDlgHtml(d.id) : '';
  const items = rm ? rm.items : [];
  const pend = items.filter(i => i.state === 'pending').sort((a, b) => a.when.localeCompare(b.when));
  const done = items.filter(i => i.state !== 'pending').sort((a, b) => b.when.localeCompare(a.when));
  const adds = q.filter(x => x.op === 'add');
  const addLi = adds.map(x => `<li class="remit"><div class="remtop"><div><div class="t av">${esc(dtLocalCa(x.when_local))}${x.rep && x.rep.freq !== 'once' ? ' · ↻' : ''}</div><div>${x.reason ? esc(x.reason) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div><div class="t">${esc(repText(x.rep))}</div><div class="bdgs"><span class="bdg sync">↻ Pendent de sincronització</span></div></div></div>
    <div class="remact"><button class="btn small ghost" data-act="remdiscard" data-opid="${esc(x.id)}">Descarta</button></div></li>`).join('');
  const total = pend.length + adds.length;
  const none = '<p class="hint" style="margin:0">No hi ha recordatoris pendents</p>';
  const stateLbl = i => i.state === 'confirmed' ? '<span class="st ok">✓ Confirmat</span>' : i.state === 'awaiting' ? '<span class="st wait">Pendent de confirmació</span>' : i.state === 'unconfirmed' ? '<span class="st fail">Sense confirmació</span>' : i.state === 'cancelled' ? '<span class="st wait">Cancel·lat</span>' : i.state === 'done' ? '<span class="st ok">✓ Fet</span>' : i.state === 'missed' ? '<span class="st fail">No realitzat</span>' : '<span class="st wait">Acabat</span>';
  const confInfo = i => (i.attempts ? `Importància: ${prioTxt(i.prio)}${i.prio === 'no' ? '' : ' · Intents: ' + i.attempts}${i.state === 'confirmed' && i.confirmed ? ' · Confirmat a les ' + esc(hhmmCa(i.confirmed)) : ''}` : '');
  const doneLi = i => `<li><div><div class="t av">${esc(dtCa(i.when))}</div>${confInfo(i) ? `<div class="t">${confInfo(i)}</div>` : ''}<div>${i.reason ? esc(i.reason.charAt(0).toUpperCase() + i.reason.slice(1)) : '<span class="hint" style="margin:0">Sense motiu</span>'}</div></div>${stateLbl(i)}</li>`;
  return `${back}${head}${failH}${offline}${form}
    <div class="twocol"><div><h2>Pendents <span class="cnt">${total}</span></h2><div class="panel">${total ? `<ul class="log">${addLi}${pend.map(i => remItemHtml(i, d.id, q)).join('')}</ul>` : none}</div></div>
    <div><h2>Realitzats <span class="cnt">${done.length}</span></h2><div class="panel">${done.length ? `<ul class="log">${done.map(doneLi).join('')}</ul>` : '<p class="hint" style="margin:0">Encara no se n’ha executat cap.</p>'}</div></div></div>
    <p class="hint">Llista real guardada a la Raspberry; la veuen i la poden gestionar tots els familiars. També pots dir-li a la Iaia: «Recorda’m demà a les deu…».</p>${dlg}`;
}

function vAdd() {
  const a = S.add;
  const bar = `<div class="steps">${[1, 2, 3].map(i => `<i class="${i <= a.step ? 'on' : ''}"></i>`).join('')}</div>`;
  const head = `<header class="top"><div><h1>Afegeix una Iaia</h1><p class="sub">Pas ${a.step} de 3</p></div>${connBadge()}</header>${bar}`;
  const err = a.err ? `<div class="note err">${esc(a.err)}</div>` : '';
  if (a.step === 1) {
    const bt = btSupported() ? 'Disponible en aquest navegador.' : (S.settings.mode === 'demo' ? 'Aquí es simula. A l’iPhone no existeix el Bluetooth web.' : 'No disponible en aquest navegador (iPhone/Safari no ho permet).');
    return head + `<p class="sub" style="margin-bottom:14px">Endolla la Iaia al corrent i espera que digui que està a punt.</p>
      <button class="opt" data-act="method" data-m="code"><span class="ico">🏷️</span><div><b>Amb el codi de l’etiqueta</b><span>Funciona a iPhone i Android. Escriu el número de sèrie IAIA-XXXX-XXXX.</span></div></button>
      <button class="opt" data-act="method" data-m="bt"><span class="ico">📡</span><div><b>Amb Bluetooth</b><span>${bt}</span></div></button>`;
  }
  if (a.step === 2 && a.method === 'code') {
    return head + `<div class="panel"><label for="code" style="margin-top:0">Número de sèrie</label>
      <input type="text" id="code" class="code" value="${esc(a.code)}" placeholder="IAIA-XXXX-XXXX" inputmode="text" autocomplete="off" autocapitalize="characters" spellcheck="false">
      <p class="hint">És a l’etiqueta de la base de la Iaia.</p>${err}
      ${S.settings.mode === 'demo' ? '<button class="chip" data-act="democode">Fes servir el codi de prova</button>' : ''}</div>
      <button class="btn block" id="pairbtn" data-act="pair" ${CODE_RE.test(a.code) && !a.busy ? '' : 'disabled'}>${a.busy ? 'Comprovant…' : 'Continua'}</button>
      <p style="text-align:center;margin-top:12px"><button class="chip" data-act="back1">‹ Canvia el mètode</button></p>`;
  }
  if (a.step === 2 && a.method === 'bt') {
    return head + `<div class="panel" style="text-align:center">${a.busy ? '<div class="radar">📡</div><b>Cercant la Iaia a prop…</b><p class="hint">Acosta el mòbil a la Iaia.</p>' : '<div class="radar" style="animation:none">📡</div><p class="hint">Cerca dispositius «IAIA-…» per Bluetooth.</p>'}${err}</div>
      <button class="btn block" data-act="scan" ${a.busy ? 'disabled' : ''}>${a.busy ? 'Cercant…' : 'Cerca per Bluetooth'}</button>
      <p style="text-align:center;margin-top:12px"><button class="chip" data-act="back1">‹ Canvia el mètode</button></p>`;
  }
  return head + `<div class="note ok">✓ Dispositiu trobat: <b>${esc(a.code)}</b></div>
    <div class="panel"><label for="nm" style="margin-top:0">Com la anomenem?</label>
    <input type="text" id="nm" value="${esc(a.name)}" maxlength="30" placeholder="Iaia de l’àvia"></div>
    <button class="btn block" data-act="save">Afegeix a la meva llista</button>`;
}

function vSet() {
  const s = S.settings, demo = s.mode === 'demo';
  const sim = demo ? `<h2>Simulador</h2><div class="panel"><p class="hint" style="margin:0 0 6px">Apaga una Iaia simulada per veure l’estat «Inactiu».</p>
    ${S.devices.length ? S.devices.map(d => `<div class="sw"><span>${esc(d.name)}</span><input type="checkbox" class="tog" data-act="power" data-id="${esc(d.id)}" ${S.tr.isOn(d.id) ? 'checked' : ''}></div>`).join('') : '<p class="hint">Afegeix primer un dispositiu.</p>'}
    <div class="sw"><span>Veu al mòbil en enviar</span><input type="checkbox" class="tog" data-act="sound" ${s.sound ? 'checked' : ''}></div></div>` : '';
  const real = demo ? '' : `<div class="panel"><label for="url" style="margin-top:0">Broker MQTT (WebSocket segur)</label>
      <input type="url" id="url" value="${esc(s.url)}" placeholder="wss://broker.ejemplo.com:8884/mqtt" autocapitalize="off">
      <label for="usr">Usuari</label><input type="text" id="usr" value="${esc(s.user)}" autocapitalize="off" autocomplete="off">
      <label for="pw">Contrasenya</label><input type="password" id="pw" value="${esc(s.pass)}" autocomplete="off">
      <label for="pfx">Prefix de temes</label><input type="text" id="pfx" value="${esc(s.prefix)}" autocapitalize="off">
      <p class="hint">Es desen només en aquest mòbil. Fes servir un usuari amb permisos limitats als teus temes.</p>
      <div style="margin-top:12px"><button class="btn small" data-act="saveconn">Desa i connecta</button></div></div>`;
  return `<header class="top"><div><h1>Configuració</h1><p class="sub">Versió 0.1 (prototip)</p></div>${connBadge()}</header>
    <div class="seg"><button data-act="mode" data-m="demo" class="${demo ? 'act' : ''}">Demo</button><button data-act="mode" data-m="mqtt" class="${demo ? '' : 'act'}">Connexió real</button></div>
    <h2>Aparença</h2><div class="panel">
      <div class="seg" role="group" aria-label="Tema">${SCHEMES.map(([v, n]) => `<button data-act="scheme" data-v="${v}" class="${theme.scheme === v ? 'act' : ''}">${n}</button>`).join('')}</div>
      <label>Color del tema</label>
      <div class="swatches" role="group" aria-label="Color del tema">${Object.entries(SEEDS).map(([k, [n, c]]) => `<button class="swatch ${theme.seed === k ? 'act' : ''}" data-act="seed" data-v="${k}" style="background:${c}" aria-label="${n}" aria-pressed="${theme.seed === k}" title="${n}"></button>`).join('')}</div>
    </div>
    <h2>El teu nom</h2><div class="panel"><label for="myname" style="margin-top:0">Així et veurà la teva família als missatges</label>
      <div class="row"><input type="text" id="myname" value="${esc(s.name || '')}" maxlength="30" placeholder="Per exemple: Maria" autocomplete="off"><button class="btn small" data-act="savename">Desa</button></div></div>
    ${real}${sim}
    <h2>Dades</h2><div class="panel"><button class="btn small danger" data-act="reset">Esborra-ho tot en aquest mòbil</button></div>`;
}

/* ---------- render ---------- */
const app = $('#app');
const hash = () => location.hash.slice(1) || 'inicio';
function render(keep) {
  voiceAbort();
  const h = hash(); let html;
  if (h === 'nuevo') html = vAdd();
  else if (h === 'ajustes') html = vSet();
  else if (h.startsWith('d-') && dev(h.slice(2))) html = vDev(dev(h.slice(2)));
  else if (h.startsWith('s-') && dev(h.slice(2))) html = vSys(dev(h.slice(2)));
  else if (h.startsWith('r-') && dev(h.slice(2))) html = vRem(dev(h.slice(2)));
  else html = vHome();
  app.innerHTML = html + tabbar(h);
  if (!keep) window.scrollTo(0, 0);
}
function refresh() {   // actualizaciones en vivo sin tocar lo que el usuario está escribiendo
  const h = hash();
  if (h === 'nuevo') { const b = $('.top .badge'); if (b) b.outerHTML = connBadge(); return; }
  if (h === 'ajustes') { const b = $('.top .badge'); if (b) b.outerHTML = connBadge(); return; }
  if (h.startsWith('d-') && dev(h.slice(2))) {
    const d = dev(h.slice(2)), o = isOnline(d.id);
    const st = $('#dst'); if (st) st.innerHTML = statusHtml(d);
    const lg = $('#log'); if (lg) lg.innerHTML = logHtml(d.id);
    const pr = $('#pingres'); if (pr) pr.innerHTML = pingHtml(d.id);
    const tl = $('#tiles'); if (tl) tl.innerHTML = tilesHtml(d.id);
    const busy = !!$('#call[data-busy],#send[data-busy]');
    ['#send', '#call'].forEach(q => { const b = $(q); if (b && !busy) b.disabled = !o; });
    const hint = $('#sendhint'); if (hint) hint.textContent = o ? '' : 'Inactiva: no es pot enviar fins que torni a connectar-se.';
    return;
  }
  if (h.startsWith('r-') && (S.remui || S.remdlg)) return;   // no es repinta el formulari mentre s'està escrivint
  render(true);
}
setInterval(() => { if (/^[sr]-/.test(hash())) refresh(); }, 15000);   // «fa X min» al dia

/* ---------- dictat per veu (Web Speech API, només al navegador; el text no s'envia fins que l'usuari ho decideix) ---------- */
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
  const act = voice.st === 'rec' || voice.st === 'proc', id = hash().slice(2);
  mic.classList.toggle('rec', voice.st === 'rec');
  mic.disabled = voice.st === 'proc';
  mic.setAttribute('aria-label', voice.st === 'rec' ? 'Atura la gravació' : 'Dicta el missatge amb la veu');
  ['#call', '#send'].forEach(q => {
    const b = $(q); if (!b) return;
    if (act) { b.disabled = true; b.setAttribute('data-busy', 'veu'); }
    else if (b.getAttribute('data-busy') === 'veu') { b.removeAttribute('data-busy'); b.disabled = !isOnline(id); }
  });
  let h = '', cls = 'vbar';
  if (voice.st === 'rec') h = `<div class="vtxt"><span class="rd"></span><b>Gravant…</b> Parla ara, a prop del micròfon, i prem «Atura» quan acabis.</div>${joinCum([voice.acc, voice.fin, voice.interim]) ? `<div class="vint">${esc(joinCum([voice.acc, voice.fin, voice.interim]))}</div>` : ''}<div class="vact"><button class="btn small" type="button" data-act="vtoggle">⏹ Atura</button><button class="btn small ghost" type="button" data-act="vcancel">Cancel·la</button></div>`;
  else if (voice.st === 'proc') h = `<div class="vtxt"><b>Transcrivint…</b></div><div class="vact"><button class="btn small ghost" type="button" data-act="vcancel">Cancel·la</button></div>`;
  else if (voice.st === 'done') h = `<div class="vtxt">✔ <b>Text transcrit.</b> Revisa’l i corregeix-lo abans d’enviar-lo.</div><div class="vact"><button class="btn small ghost" type="button" data-act="vstart">🎤 Torna a gravar</button><button class="btn small ghost" type="button" data-act="vclear">Esborra</button></div>`;
  else if (voice.st === 'err') { cls += ' err'; h = `<div class="vtxt">⚠ ${esc(voice.msg)}</div>${voice.trace.length ? `<div class="vint">Diagnòstic: ${esc(voice.trace.join(' › '))}</div>` : ''}<div class="vact"><button class="btn small ghost" type="button" data-act="vstart">🎤 Torna-ho a provar</button></div>`; }
  bar.className = cls; bar.hidden = !h; bar.innerHTML = h;
}
function voiceSet(st, msg) { voice.st = st; voice.msg = msg || ''; voiceUI(); }
function voiceAbort() {   // cancel·la sense tocar el text (canvi de vista, app en segon pla…)
  clearTimeout(voice.timer); clearTimeout(voice.startT);
  voice.sid++;                                   // els esdeveniments tardans de la sessió anterior s'ignoren
  const r = voice.rec; voice.rec = null;
  if (r) { try { r.abort(); } catch (_) { } voice.endAt = Date.now(); }
  voice.st = 'idle'; voice.msg = ''; voice.interim = '';
}
function joinCum(parts) {   // Chrome Android repeteix el text acumulat en cada resultat: no s'afegeix el que ja hi és
  let cur = '';
  for (let p of parts) {
    p = (p || '').replace(/\s+/g, ' ').trim(); if (!p) continue;
    if (!cur || p.toLowerCase().startsWith(cur.toLowerCase())) cur = p;
    else if (cur.toLowerCase().endsWith(p.toLowerCase())) continue;
    else cur += ' ' + p;
  }
  return cur;
}
function voiceListen() {   // engega una sessió d'escolta; si el navegador la talla abans d'hora, se'n pot engegar una altra
  const C = speechCtor(); let r;
  // iPhone (WebKit): amb un reconeixedor nou a cada pulsació, el segon dictat sovint no rep àudio perquè Safari encara té
  // el micròfon del primer. Per això a iOS es reutilitza SEMPRE el mateix objecte i s'espera una mica entre sessions.
  if (isIOS && voice.shared) r = voice.shared;
  else { try { r = new C(); } catch (_) { return false; } if (isIOS) voice.shared = r; }
  const sid = ++voice.sid;
  r.lang = 'ca-ES'; r.interimResults = true; r.maxAlternatives = 1;
  r.continuous = !isIOS;   // sense tallar-se a la primera pausa (a iPhone és poc fiable, allà es manté curt)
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
    catch (_) {   // iOS: «already started» si la sessió anterior encara no s'ha tancat del tot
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
  if (voice.st === 'rec' || voice.st === 'proc') return;
  const ta = $('#msg'); if (!ta) return;
  if (!speechCtor()) return voiceSet('err', VOICE_ERR.unsupported);
  voice.base = ta.value === voice.last ? '' : ta.value;   // si el text dictat no s'ha tocat, es reemplaça; si no, s'afegeix al final
  voice.acc = ''; voice.tries = 0; voice.trace = [];
  voiceSet('rec');
  if (!voiceListen()) voiceSet('err', 'No s’ha pogut iniciar el micròfon.');
}
function voiceEnd(sid) {
  if (sid !== voice.sid || !voice.rec) return;
  clearTimeout(voice.timer); voice.rec = null; voice.endAt = Date.now();
  const txt = joinCum([voice.acc, voice.fin, voice.interim]);
  // el navegador ha tallat sense que l'usuari parés: si no hi ha res, es reintenta (màx. 2 cops) abans de donar error
  const retryable = !voice.err || voice.err === 'no-speech' || (isIOS && voice.err === 'aborted');
  if (voice.st === 'rec' && !txt && voice.tries < 2 && retryable) {
    voice.tries++; if (voiceListen()) return;
  }
  // el navegador ha tallat per una pausa però ja hi ha text: es continua escoltant fins que l'usuari premi «Atura»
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
  ta.value = merged; voice.last = merged; $('#cnt').textContent = merged.length + '/300';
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

/* ---------- acciones ---------- */
function addLog(id, e) { (S.logs[id] = S.logs[id] || []).unshift(e); S.logs[id] = S.logs[id].slice(0, 30); saveLogs(); }
async function doSend(id, ask) {
  const ta = $('#msg'), text = ta.value.trim();
  if (!text) return toast('Escriu primer un missatge.');
  const e = { mid: uid(), text, t: Date.now(), state: 'sending', ask: !!ask, from: S.settings.name || '' }; addLog(id, e); refresh();
  const btns = [$('#send'), $('#call')]; btns.forEach(b => { b.disabled = true; b.dataset.busy = '1'; });
  try {
    if (ask) {
      const r = await S.tr.ask(id, text, st => { e.state = st; saveLogs(); refresh(); }, e.mid);
      if (r.text) { e.state = 'replied'; e.reply = r.text; toast('Ha respost: ' + r.text.slice(0, 80)); }
      else { e.state = 'noreply'; toast('La persona no ha respost.'); }
    } else {
      await S.tr.send(id, text, st => { e.state = st; saveLogs(); refresh(); }, e.mid);
      e.state = 'said'; toast('La Iaia ha parlat ✓');
    }
  } catch (err) { e.state = 'failed'; e.err = err.message; toast(err.message); }
  saveLogs(); btns.forEach(b => { delete b.dataset.busy; }); refresh();
}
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
const actions = {
  remnew() { S.remui = { mode: 'new', f: formFrom(null), err: '' }; render(true); setTimeout(() => { const e = $('#rf-reason'); if (e) e.focus(); }, 50); },
  remedit(el) { const id = hash().slice(2), it = ((S.rem[id] || {}).items || []).find(i => i.id === el.dataset.rid); if (!it) return; S.remui = { mode: 'edit', rid: it.id, rev: it.rev, f: formFrom(it), err: '' }; render(true); },
  sopreview() { const e = $('#rf-snd'); soPlay(e ? e.value : 'defecte'); },
  remformno() { S.remui = null; render(true); },
  rday(el) { const f = S.remui.f, d = +el.dataset.d; f.days = f.days.includes(d) ? f.days.filter(x => x !== d) : f.days.concat(d); render(true); },
  rend(el) { S.remui.f.hasEnd = el.dataset.v === '1'; if (!S.remui.f.hasEnd) S.remui.f.until = ''; render(true); },
  remsave() {
    const id = hash().slice(2), u = S.remui, f = u.f; u.err = '';
    if (!f.date || !f.time) u.err = 'Escull la data i l’hora.';
    else if (f.freq === 'once' && (f.date + 'T' + f.time) <= nowMad()) u.err = 'La data i l’hora ja han passat.';
    else if (f.freq === 'custom' && !(f.interval >= 1 && f.interval <= 365)) u.err = 'La repetició ha de ser d’entre 1 i 365.';
    else if (f.freq !== 'once' && f.hasEnd && !f.until) u.err = 'Escull la data en què acaba la repetició o tria «Sense final».';
    else if (f.freq !== 'once' && f.hasEnd && f.until < f.date) u.err = 'La data final no pot ser anterior a l’inici.';
    if (u.err) return render(true);
    const op = { op: u.mode === 'edit' ? 'edit' : 'add', rid: u.mode === 'edit' ? u.rid : uid() + uid(), reason: f.reason.trim(), when_local: f.date + 'T' + f.time, rep: repFrom(f), snd: f.snd, prio: f.prio };
    if (u.mode === 'edit') op.rev = u.rev;
    S.remui = null; remEnqueue(id, op, f.reason.trim() || 'Recordatori'); toast(isOnline(id) ? 'Enviant a la Iaia…' : 'Desat al mòbil: s’enviarà quan la Iaia estigui connectada.');
  },
  remtoggle(el) { const id = hash().slice(2); const it = ((S.rem[id] || {}).items || []).find(i => i.id === el.dataset.rid); remEnqueue(id, { op: 'toggle', rid: el.dataset.rid, enabled: el.checked, rev: it && it.rev }, it && it.reason); },
  remcancel(el) { S.remdlg = { rid: el.dataset.rid }; render(true); },
  remdlgno() { S.remdlg = null; render(true); },
  remdlgok(el) { const id = hash().slice(2), rid = S.remdlg.rid, it = ((S.rem[id] || {}).items || []).find(i => i.id === rid); S.remdlg = null; remEnqueue(id, { op: 'cancel', rid, scope: el.dataset.scope }, it && it.reason); },
  remdismiss(el) { const id = hash().slice(2); S.remfail[id] = (S.remfail[id] || []).filter(f => f.opid !== el.dataset.opid); saveRemq(); render(true); },
  remdiscard(el) { const id = hash().slice(2); S.remq[id] = (S.remq[id] || []).filter(o => o.id !== el.dataset.opid); saveRemq(); render(true); },
  hideinstall() { store.save('hideInstall', true); render(); },
  async install() { if (deferredInstall) { deferredInstall.prompt(); deferredInstall = null; render(); } },
  preset(el) { const ta = $('#msg'); ta.value = el.dataset.t; $('#cnt').textContent = ta.value.length + '/300'; },
  vtoggle() { voice.st === 'rec' ? voiceStop() : voiceStart(); },
  vstart() { voiceStart(); },
  vcancel() { voiceAbort(); voiceUI(); },
  vclear() { const ta = $('#msg'); if (ta) { ta.value = ''; $('#cnt').textContent = '0/300'; } voice.last = ''; voiceSet('idle'); },
  send() { doSend(hash().slice(2), false); },
  call() { doSend(hash().slice(2), true); },
  ping() { doPing(hash().slice(2)); },
  rename() {
    const id = hash().slice(2), v = $('#rn').value.trim(); if (!v) return toast('El nom no pot estar buit.');
    dev(id).name = v; saveDevices(); $('#dname').textContent = v; toast('Nom desat');
  },
  del(el) {
    if (!el.dataset.sure) { el.dataset.sure = 1; el.textContent = 'Prem una altra vegada per confirmar'; return; }
    const id = hash().slice(2); S.tr.unwatch(id);
    S.devices = S.devices.filter(d => d.id !== id); delete S.logs[id]; delete S.hist[id]; store.save('hist', S.hist); saveDevices(); saveLogs();
    location.hash = 'inicio'; toast('Dispositiu eliminat');
  },
  method(el) { S.add = Object.assign(S.add, { method: el.dataset.m, step: 2, err: '', code: '', busy: false }); render(); },
  back1() { S.add.step = 1; S.add.err = ''; render(); },
  democode() { S.add.code = 'IAIA-DEMO-0001'; render(); },
  async pair() {
    S.add.busy = true; S.add.err = ''; render();
    try { const r = await S.tr.pair(S.add.code); if (dev(r.id)) throw new Error('Aquest dispositiu ja és a la teva llista.'); finishPair(r.id); }
    catch (e) { S.add.busy = false; S.add.err = e.message; render(); }
  },
  async scan() {
    S.add.busy = true; S.add.err = ''; render();
    try {
      const r = await scanBT();
      if (CODE_RE.test(r.code)) { const p = await S.tr.pair(r.code); if (dev(p.id)) throw new Error('Aquest dispositiu ja és a la teva llista.'); finishPair(p.id); }
      else { S.add.method = 'code'; S.add.busy = false; S.add.err = `Trobada «${r.name}», però falta confirmar: escriu el codi de l’etiqueta.`; render(); }
    } catch (e) { S.add.busy = false; S.add.err = e.name === 'NotFoundError' ? 'No s’ha seleccionat cap dispositiu.' : e.message; render(); }
  },
  save() {
    const name = ($('#nm').value || '').trim() || 'Iaia', id = S.add.code;
    S.devices.push({ id, name }); saveDevices(); S.tr.watch(id);
    S.add = { step: 1, method: null, code: '', name: 'Iaia', busy: false, err: '', found: '' };
    location.hash = 'd-' + id; toast('Dispositiu afegit ✓');
  },
  scheme(el) { theme.scheme = el.dataset.v; store.save('theme', theme); applyTheme(); render(true); },
  seed(el) { theme.seed = el.dataset.v; store.save('theme', theme); applyTheme(); render(true); },
  mode(el) { S.settings.mode = el.dataset.m; store.save('settings', S.settings); useTransport(); render(); },
  saveconn() {
    Object.assign(S.settings, { url: $('#url').value.trim(), user: $('#usr').value.trim(), pass: $('#pw').value, prefix: $('#pfx').value.trim() || 'iaia' });
    store.save('settings', S.settings); useTransport(); toast('Connectant…');
  },
  power(el) { S.tr.setPower(el.dataset.id, el.checked); toast(el.checked ? 'Iaia encesa' : 'Iaia apagada'); },
  savename() { S.settings.name = ($('#myname').value || '').replace(/\s+/g, ' ').trim().slice(0, 30); store.save('settings', S.settings); toast(S.settings.name ? 'Nom desat: ' + S.settings.name : 'Nom esborrat'); },
  sound(el) { S.settings.sound = el.checked; store.save('settings', S.settings); },
  reset(el) {
    if (!el.dataset.sure) { el.dataset.sure = 1; el.textContent = 'Prem una altra vegada per confirmar'; return; }
    try { Object.keys(localStorage).filter(k => k.startsWith('iaia.')).forEach(k => localStorage.removeItem(k)); } catch { }
    location.hash = 'inicio'; location.reload();
  }
};
app.addEventListener('input', e => {   // formulari de recordatoris: el que s'escriu es guarda a l'estat (sense repintar)
  const el = e.target.closest('[data-rf]'); if (!el || !S.remui) return; const k = el.dataset.rf;
  S.remui.f[k] = k === 'interval' ? parseInt(el.value, 10) || 0 : el.value;
});
app.addEventListener('change', e => {   // els camps que canvien quins altres es veuen sí que repinten
  const el = e.target.closest('[data-rf]'); if (!el || !S.remui) return; const k = el.dataset.rf;
  if (k === 'freq' || k === 'unit' || k === 'prio') { S.remui.f[k] = el.value; render(true); }
});
app.addEventListener('click', e => { const el = e.target.closest('[data-act]'); if (el && el.type !== 'checkbox' && actions[el.dataset.act]) actions[el.dataset.act](el); });
app.addEventListener('change', e => { const el = e.target.closest('[data-act]'); if (el && el.type === 'checkbox' && actions[el.dataset.act]) actions[el.dataset.act](el); });
app.addEventListener('input', e => {
  if (e.target.id === 'msg') $('#cnt').textContent = e.target.value.length + '/300';
  if (e.target.id === 'code') {
    const raw = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12);
    const f = [raw.slice(0, 4), raw.slice(4, 8), raw.slice(8, 12)].filter(Boolean).join('-');
    e.target.value = f; S.add.code = f; S.add.err = '';
    const b = $('#pairbtn'); if (b) b.disabled = !CODE_RE.test(f);
  }
});
window.addEventListener('hashchange', () => render());
document.addEventListener('visibilitychange', () => { if (document.hidden && (voice.st === 'rec' || voice.st === 'proc')) { voiceAbort(); voiceUI(); } });

/* ---------- arranque ---------- */
applyTheme();
useTransport();
render();
setInterval(() => { if (hash() !== 'nuevo' && hash() !== 'ajustes') refresh(); }, 10000);
/* Recarga automática cada 5 minutos: coge la versión nueva de la app (el service worker es "red primero")
   y reconecta con el broker. Solo recarga si nadie está usando la app: no se interrumpe una llamada,
   un mensaje a medio escribir ni los ajustes. Si no es el momento, lo reintenta cada 30 s. */
const AUTO_RELOAD_MS = 5 * 60 * 1000;
const loadedAt = Date.now();
function idleForReload() {
  if (hash() === 'nuevo' || hash() === 'ajustes') return false;
  if ($('#call[data-busy],#send[data-busy],#ping[data-busy]')) return false;
  if (voice.st === 'rec' || voice.st === 'proc') return false;
  const a = document.activeElement;
  if (a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) return false;
  const m = $('#msg'); if (m && m.value !== m.defaultValue) return false;
  return true;
}
setInterval(() => {
  if (Date.now() - loadedAt >= AUTO_RELOAD_MS && idleForReload()) location.reload();
}, 30000);
if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
  navigator.serviceWorker.register('sw.js').catch(() => { /* en entornos sin SW (vista previa) la app funciona igual */ });
}
