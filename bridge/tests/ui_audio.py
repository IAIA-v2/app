import sys, glob, subprocess, time, os, json
from playwright.sync_api import sync_playwright
CFG = json.load(open(os.path.expanduser("~/.config/iaia-bridge.json")))
DEV = CFG["device_id"]
srv = subprocess.Popen([sys.executable, "-m", "http.server", "18432", "-d", "repo-app"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(1)
exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell"))[0]
ok = bad = 0
def check(n, g, w=True):
    global ok, bad
    if g == w: ok += 1
    else: bad += 1; print("FALLA", n, "->", g, "(esperat", w, ")")
def files(): return set(os.listdir(os.path.expanduser("~/.local/share/iaia-audio/files")))
init = """
localStorage.setItem('iaia.settings', JSON.stringify({mode:'mqtt', url:'wss://%s%s', user:%s, pass:%s, prefix:'iaia', sound:false, name:'Prova'}));
localStorage.setItem('iaia.devices', JSON.stringify([{id:'%s', name:'Iaia'}]));
localStorage.setItem('iaia.audprefix', JSON.stringify('e2e-'));
""" % (CFG["host"], CFG.get("ws_path","/mqtt"), json.dumps(CFG["username"]), json.dumps(CFG["password"]), DEV)
try:
  with sync_playwright() as p:
    b = p.chromium.launch(executable_path=exe, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
    for name, vp in (("mobil", (375, 740)), ("pc", (1280, 800))):
        ctx = b.new_context(viewport={"width": vp[0], "height": vp[1]}, permissions=["microphone"]); ctx.add_init_script(init)
        pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://localhost:18432/index.html#d-" + DEV); 
        pg.wait_for_function("isOnline('%s')" % DEV, timeout=30000)
        check(name + " dos botons", pg.locator("#mic").count() == 1 and pg.locator("#vmic").count() == 1)
        check(name + " no se solapen", pg.evaluate("(()=>{const a=$('#mic').getBoundingClientRect(),b=$('#vmic').getBoundingClientRect();return a.left>=b.right})()"))
        before = files()
        # --- gravar, escoltar, enviar ---
        pg.click("#vmic"); pg.wait_for_selector("#vmt", timeout=8000); time.sleep(2.4)
        t = pg.inner_text("#vmbar"); check(name + " mostra durada", "Gravant" in t and "/ 1:00" in t)
        pg.click("#vmbar [data-act=vmtoggle]"); pg.wait_for_selector("#vmbar .vp", timeout=8000)
        t = pg.inner_text("#vmbar"); check(name + " revisio", "Escolta" in t and "Envia" in t and "Torna a gravar" in t and "Cancel·la" in t)
        pg.click("#vmbar .vp-btn"); time.sleep(.8)
        check(name + " previa sona", pg.evaluate("AP.aid==='prev' && AP.el && AP.el.currentTime>0.2"))
        pg.click("#vmbar .vp-btn")   # pausa
        # tornar a gravar -> cancel·lar
        pg.click("#vmbar [data-act=vmredo]"); pg.wait_for_selector("#vmt", timeout=8000); time.sleep(1.6); pg.click("#vmbar [data-act=vmtoggle]"); pg.wait_for_selector("#vmbar .vp")
        pg.click("#vmbar [data-act=vmcancel]"); check(name + " cancel·la", pg.evaluate("$('#vmbar').hidden && vm.st==='idle'"))
        # gravar i enviar
        pg.click("#vmic"); pg.wait_for_selector("#vmt"); time.sleep(2.2); pg.click("#vmbar [data-act=vmtoggle]"); pg.wait_for_selector("#vmbar .vp")
        pg.click("#vmbar [data-act=vmsend]")
        t_w = time.time()
        while not (files() - before) and time.time() - t_w < 40: time.sleep(0.3)      # el fitxer arriba a la Pi
        pg.wait_for_function("(S.audq[%r]||[]).length===0" % DEV, timeout=40000)   # i la Pi el dóna per rebut: la cua es buida
        new = files() - before; check(name + " fitxer a la Pi", len(new) == 1)
        aid = list(new)[0][:-4] if new else ""
        check(name + " cua buida", pg.evaluate("(S.audq[%r]||[]).length===0" % DEV))
        # historial publicat per la Pi amb l'element d'àudio (mateix id)
        pg.wait_for_function("(S.hist[%r]||[]).some(i=>i.id==%r)" % (DEV, aid), timeout=20000) if False else None
        # --- descàrrega des de la Pi (sense cau local) ---
        pg.evaluate("(a)=>Promise.all([audBlob.del('cache',a)]).then(()=>{ if(AP.urls[a]){delete AP.urls[a]} })", aid)
        r = pg.evaluate("(a)=>S.tr.audGet(%r,a).then(b=>({size:b.size,type:b.type}),e=>({err:e.message}))" % DEV, aid)
        check(name + " descarrega des de la Pi", ("size" in r and r["size"] > 1000), True)
        # --- limits i errors ---
        pg.evaluate("vmAbort()")
        pg.evaluate("()=>{navigator.mediaDevices.getUserMedia=()=>Promise.reject(Object.assign(new Error('x'),{name:'NotAllowedError'}))}")
        pg.click("#vmic"); pg.wait_for_selector("#vmbar.err"); check(name + " permis denegat", "permís" in pg.inner_text("#vmbar"))
        pg.reload(); pg.wait_for_function("isOnline('%s')" % DEV, timeout=30000)
        pg.click("#vmic"); pg.wait_for_selector("#vmt"); time.sleep(.3); pg.click("#vmbar [data-act=vmtoggle]")
        pg.wait_for_selector("#vmbar.err", timeout=5000); check(name + " gravacio massa curta", "No s’ha detectat" in pg.inner_text("#vmbar"))
        pg.click("#vmbar [data-act=vmcancel]")
        if name == "mobil":
            pg.click("#vmic"); pg.wait_for_selector("#vmt"); pg.wait_for_selector("#vmbar .vp", timeout=75000)
            check(name + " limit 60 s (gravacio real)", pg.evaluate("vm.st==='review' && vm.dur<=60 && vm.dur>=59.5") )
            pg.click("#vmbar [data-act=vmcancel]")
        # --- sense connexio: queda a la cua i s'envia en tornar ---
        pg.evaluate("S.tr.stop()"); time.sleep(.3); before = files()
        pg.click("#vmic"); pg.wait_for_selector("#vmt"); time.sleep(2.2); pg.click("#vmbar [data-act=vmtoggle]"); pg.wait_for_selector("#vmbar .vp")
        pg.click("#vmbar [data-act=vmsend]"); time.sleep(1.5)
        check(name + " pendent a la cua", pg.evaluate("(S.audq[%r]||[]).length===1 && S.audq[%r][0].st==='pending'" % (DEV, DEV)))
        check(name + " text pendent", "Pendent d’enviar" in pg.inner_text("#log"))
        check(name + " sense fitxer nou", files() == before)
        pg.evaluate("S.tr.start()"); pg.wait_for_function("(S.audq[%r]||[]).length===0" % DEV, timeout=40000)
        check(name + " enviat en reconnectar", len(files() - before) == 1)
        check(name + " sense desbordament/errors", (pg.evaluate("document.documentElement.scrollWidth>innerWidth"), errs), (False, []))
        pg.screenshot(path=f"audio_{name}.png", full_page=True)
        ctx.close()
    b.close()
finally: srv.kill()
print("OK", ok, "FALLES", bad)
