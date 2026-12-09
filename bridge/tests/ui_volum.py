import sys, glob, subprocess, time, os, json
from playwright.sync_api import sync_playwright
CFG = json.load(open(os.path.expanduser("~/.config/iaia-bridge.json"))); DEV = CFG["device_id"]
srv = subprocess.Popen([sys.executable, "-m", "http.server", "18433", "-d", "repo-app"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(1)
exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell"))[0]
OVOS = os.path.expanduser("~/.venvs/ovos/bin/python")
ok = bad = 0
def check(n, g, w=True):
    global ok, bad
    if g == w: ok += 1
    else: bad += 1; print("FALLA", n, "->", g, "(esperat", w, ")")
VF = os.path.expanduser("~/.local/share/iaia-volum/volum.json")
def vol(): return json.load(open(VF))
init = """
localStorage.setItem('iaia.settings', JSON.stringify({mode:'mqtt', url:'wss://%s%s', user:%s, pass:%s, prefix:'iaia', sound:false, name:'Prova'}));
localStorage.setItem('iaia.devices', JSON.stringify([{id:'%s', name:'Iaia'}]));
""" % (CFG["host"], CFG.get("ws_path","/mqtt"), json.dumps(CFG["username"]), json.dumps(CFG["password"]), DEV)
try:
  with sync_playwright() as p:
    b = p.chromium.launch(executable_path=exe)
    for name, vp in (("mobil", (375, 740)), ("pc", (1280, 800))):
        ctx = b.new_context(viewport={"width": vp[0], "height": vp[1]}); ctx.add_init_script(init)
        pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://localhost:18433/index.html#d-" + DEV); pg.wait_for_function("isOnline('%s') && S.vol['%s']" % (DEV, DEV), timeout=30000)
        subprocess.run([OVOS, "-c", "from iaia_common import volum as v; v.reset('prova-ui')"], env=dict(os.environ), check=True); time.sleep(0.5)
        check(name + " panell volum", pg.locator("#volpanel #volr").count() == 1 and "Volum d’IAIA" in pg.inner_text("body"))
        pg.click("#volpanel [data-act=volreset]"); pg.wait_for_function("document.querySelector('#volpct').textContent.trim()==='50 %'", timeout=15000)
        check(name + " restablir 50", vol()["pct"] == 50)
        pg.click("#volpanel [data-act=volplus]"); pg.wait_for_function("document.querySelector('#volpct').textContent.trim()==='60 %'", timeout=15000)
        check(name + " +10 aplicat a la Pi", vol()["pct"] == 60)
        pg.click("#volpanel [data-act=volminus]"); pg.click("#volpanel [data-act=volminus]") if False else None
        pg.wait_for_function("document.querySelector('#volpct').textContent.trim()==='50 %'", timeout=15000)
        check(name + " -10 aplicat a la Pi", vol()["pct"] == 50)
        # lliscar: moltes entrades, el valor final arriba i no s'envien desenes d'ordres
        rev0 = vol()["rev"]
        pg.evaluate("""(async()=>{const r=document.querySelector('#volr');for(const v of [55,60,65,70,75,80,85,90,85,80,75]){r.value=v;r.dispatchEvent(new Event('input',{bubbles:true}));await new Promise(k=>setTimeout(k,60));}r.dispatchEvent(new Event('change',{bubbles:true}));})()""")
        pg.wait_for_function("document.querySelector('#volpct').textContent.trim()==='75 %%' && !S.volp['%s']" % DEV, timeout=15000)
        v = vol(); check(name + " valor final 75", v["pct"] == 75); check(name + " poques ordres (%d)" % (v["rev"] - rev0), v["rev"] - rev0 <= 4)
        # sincronització veu->app: canvi fet a la Pi arriba a l'app sense tocar-la
        subprocess.run([OVOS, "-c", "from iaia_common import volum as v; v.set_pct(30,'veu')"], check=True)
        subprocess.run([sys.executable, "-c", "pass"])
        # el pont només ho sap pel bus/heartbeat: es força amb l'esdeveniment del bus
        subprocess.run([OVOS, "-c", "from ovos_bus_client import MessageBusClient, Message;b=MessageBusClient();b.run_in_thread();import time;time.sleep(1);b.emit(Message('iaia.volum.changed',{'pct':30}));time.sleep(.5)"])
        pg.wait_for_function("document.querySelector('#volpct').textContent.trim()==='30 %'", timeout=15000); check(name + " veu->app 30", True)
        # fora de línia: controls desactivats i avís de dades no actualitzades
        pg.evaluate("S.status['%s'].online=false; refresh()" % DEV); time.sleep(.3)
        check(name + " offline deshabilita", pg.evaluate("document.querySelector('#volr').disabled && document.querySelector('[data-act=volplus]').disabled"))
        check(name + " offline avisa", "pot no estar actualitzat" in pg.inner_text("#volpanel"))
        pg.evaluate("S.status['%s'].online=true; S.status['%s'].ts=Date.now(); refresh()" % (DEV, DEV))
        # missatges: comptador + filtres
        check(name + " filtres", pg.locator("#logfilt .chip").count() == 3)
        txt = pg.inner_text("#logfilt")
        check(name + " comptador pendents", "pendent" in txt)
        pg.click("#logfilt [data-f=pend]"); time.sleep(.3)
        check(name + " filtre pendents", all("pendent" in t.lower() for t in pg.locator("#log li .st").all_inner_texts()) and pg.locator("#log li").count() >= 1)
        pg.click("#logfilt [data-f=conf]"); time.sleep(.3)
        check(name + " filtre confirmats", all("Confirmat" in t for t in pg.locator("#log li .st").all_inner_texts()))
        pg.click("#logfilt [data-f=all]")
        check(name + " sense errors JS", errs == [])
        if errs: print(errs)
        ctx.close()
    b.close()
finally:
    srv.terminate()
    subprocess.run([OVOS, "-c", "from iaia_common import volum as v; v.reset('prova-ui')"])
print("OK %d FALLES %d" % (ok, bad)); sys.exit(1 if bad else 0)
