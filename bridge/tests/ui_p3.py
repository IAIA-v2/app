import sys, glob, subprocess, time, os
from playwright.sync_api import sync_playwright
srv = subprocess.Popen([sys.executable, "-m", "http.server", "18431", "-d", "repo-app"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(1)
exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell"))[0]
ok = bad = 0
def check(n, g, w):
    global ok, bad
    if g == w: ok += 1
    else: bad += 1; print("FAIL", n, g, w)
try:
  with sync_playwright() as p:
    b = p.chromium.launch(executable_path=exe)
    for name, vp in (("mobil", (375, 740)), ("pc", (1280, 800))):
        pg = b.new_page(viewport={"width": vp[0], "height": vp[1]}); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.add_init_script("localStorage.setItem('iaia.settings', JSON.stringify({mode:'demo'}))")
        pg.goto("http://localhost:18431/index.html"); time.sleep(1)
        items=[{"id":"a","when":"2030-01-01T10:00:00+01:00","reason":"Pastilla","state":"pending","rep":{"freq":"once"},"enabled":True,"rev":1,"prio":"molt"},{"id":"f","when":"2026-12-02T08:00:00+01:00","reason":"Cap","state":"done","prio":"no","attempts":1},
          {"id":"b","when":"2026-12-01T10:00:00+01:00","reason":"Aigua","state":"awaiting","prio":"important","attempts":2},
          {"id":"c","when":"2026-12-01T09:00:00+01:00","reason":"Metge","state":"confirmed","prio":"normal","attempts":3,"confirmed":"2026-12-01T09:11:00+01:00"},
          {"id":"d","when":"2026-11-30T09:00:00+01:00","reason":"Pastilla","state":"unconfirmed","prio":"molt","attempts":5},
          {"id":"e","when":"2026-11-29T09:00:00+01:00","reason":"Antic","state":"done"}]
        pg.evaluate("(it)=>{S.devices=[{id:'t',name:'Iaia'}]; S.rem['t']={upd:1,items:it}; S.remui={mode:'new',f:formFrom(null),err:''}; location.hash='#r-t'; render(true)}", items); time.sleep(.4)
        txt=pg.inner_text("#app")
        for w in ("No important","Pendent de confirmació","✓ Confirmat","Sense confirmació","✓ Fet","Intents: 5","Importància: No important","Confirmat a les 09:11","cada 5 minuts i, passats 20 minuts"): check(name+" "+w, w in txt, True)
        pg.select_option("#rf-prio","important"); check(name+" important","cada 3 minuts i, passats 15 minuts" in pg.inner_text("#app"), True)
        pg.select_option("#rf-prio","molt"); check(name+" molt","cada 1 minut i, passats 5 minuts" in pg.inner_text("#app"), True)
        pg.select_option("#rf-prio","no"); check(name+" no","una sola vegada, i no ho repeteix" in pg.inner_text("#app"), True)
        check(name+" sense desbordament/errors", (pg.evaluate("document.documentElement.scrollWidth>innerWidth"), errs), (False, []))
        pg.screenshot(path=f"p3_{name}.png", full_page=True)
    b.close()
finally: srv.kill()
print("OK", ok, "FAILED", bad)
