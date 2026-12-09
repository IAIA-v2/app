import os, sys, subprocess, tempfile, base64, hashlib, shutil, json, time
d = tempfile.mkdtemp(); os.environ["IAIA_AUDIO_DIR"] = d + "/a"
sys.path.insert(0, os.path.expanduser("~"))
import iaia_audio as A
ok = fail = 0
def chk(c, m):
    global ok, fail
    if c: ok += 1
    else: fail += 1; print("FALLA:", m)
def mk(fmt, secs, name, extra=()):
    p = f"{d}/{name}"
    subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-f","lavfi","-i",f"sine=frequency=440:duration={secs}",*extra,p],check=True)
    return p
def up(path, aid, **over):
    data = open(path,"rb").read(); sha = hashlib.sha256(data).hexdigest()
    parts=[data[k:k+A.CHUNK_RAW] for k in range(0,len(data),A.CHUNK_RAW)]
    res=None
    for i,b in enumerate(parts):
        c=dict(id=aid,i=i,n=len(parts),size=len(data),sha=sha,data=base64.b64encode(b).decode()); c.update(over)
        res=A.put_chunk(c)
    return res, parts
webm = mk("webm", 3, "a.webm", ("-c:a","libopus","-b:a","24k"))
mp4  = mk("mp4", 3, "a.mp4", ("-c:a","aac","-b:a","48k"))
ogg  = mk("ogg", 2, "a.ogg", ("-c:a","libvorbis"))
r,_ = up(webm, "aud-webm01"); chk(r["state"]=="done" and 2.5<r["dur"]<3.6, f"webm {r}")
r,_ = up(mp4, "aud-mp4-01"); chk(r["state"]=="done", f"mp4 {r}")
r,_ = up(ogg, "aud-ogg-01"); chk(r["state"]=="done", f"ogg {r}")
chk(oct(os.stat(A.path_of("aud-webm01")).st_mode)[-3:]=="600", "perm fichero")
chk(oct(os.stat(A.files_dir()).st_mode)[-3:]=="700", "perm dir")
# duplicado
r,_ = up(webm, "aud-webm01"); chk(r["state"]=="exists", "duplicado")
# troceado multi-chunk (audio largo 40 s ruido -> más de 36 KB)
big = mk("webm", 40, "big.webm", ("-c:a","libopus","-b:a","64k"))
sz=os.path.getsize(big); r,parts = up(big,"aud-big-001"); chk(len(parts)>1 and r["state"]=="done", f"multi {len(parts)} {r}")
# orden desordenado + reenvío duplicado de un trozo
data=open(big,"rb").read(); sha=hashlib.sha256(data).hexdigest(); ps=[data[k:k+A.CHUNK_RAW] for k in range(0,len(data),A.CHUNK_RAW)]
res=[]
for i in list(reversed(range(len(ps))))+[0]:
    res.append(A.put_chunk(dict(id="aud-ord-001",i=i,n=len(ps),size=len(data),sha=sha,data=base64.b64encode(ps[i]).decode())))
chk(res[-2]["state"]=="done" or res[-1]["state"] in("done","exists"), f"desordenado {[r['state'] for r in res]}")
# incompleto -> missing
A.put_chunk(dict(id="aud-inc-001",i=0,n=len(ps),size=len(data),sha=sha,data=base64.b64encode(ps[0]).decode()))
m=A.missing_of("aud-inc-001"); chk(m==list(range(1,len(ps))), f"missing {m}")
# hash incorrecto
r,_=up(webm,"aud-bad-001",sha="0"*64); chk(r["state"]=="error" and r["code"]=="corrupt", f"sha {r}")
# dañado: contenido basura con magic webm
junk=b"\x1a\x45\xdf\xa3"+os.urandom(3000); open(d+"/j.bin","wb").write(junk)
r,_=up(d+"/j.bin","aud-jnk-001"); chk(r["state"]=="error", f"dañado {r}")
# formato no admitido
open(d+"/t.txt","w").write("#EXTM3U\nhttp://example.com/x.ts\n"*5)
r,_=up(d+"/t.txt","aud-txt-001"); chk(r["state"]=="error" and "Format" in r["msg"], f"txt {r}")
# vacío (0.2 s)
short = mk("webm",0.2,"s.webm",("-c:a","libopus"))
r,_=up(short,"aud-sht-001"); chk(r["state"]=="error" and r["code"]=="empty", f"corto {r}")
# demasiado largo (75 s)
long_ = mk("webm",75,"l.webm",("-c:a","libopus","-b:a","16k"))
r,_=up(long_,"aud-lng-001"); chk(r["state"]=="error" and r["code"] in("too_long",) or (r["state"]=="done" and r["dur"]<=61.6), f"largo {r}")
if r["state"]=="done": chk(r["dur"]<=A.MAX_SECONDS+A.MAX_SECONDS_SLACK, "recortado")
# demasiado grande
r=A.put_chunk(dict(id="aud-hug-001",i=0,n=2,size=A.MAX_UPLOAD_BYTES+1,sha="a"*64,data=base64.b64encode(b"x"*10).decode())); chk(r["code"]=="too_big", f"grande {r}")
# ids peligrosos
for bad in ("../x","a/b","", "x"*80, None, "ab"):
    r=A.put_chunk(dict(id=bad,i=0,n=1,size=1,sha="a"*64,data="AA==")); chk(r["state"]=="error", f"id {bad!r}")
chk(A.path_of("../etc/passwd") is None, "traversal")
# descarga
ch=A.read_chunks("aud-big-001"); out=b"".join(base64.b64decode(c["data"]) for c in ch)
chk(hashlib.sha256(out).hexdigest()==ch[0]["sha"] and len(out)==ch[0]["size"], "descarga íntegra")
chk(A.read_chunks("noexiste1") is None, "descarga inexistente")
# interruptor
chk(A.enabled(), "enabled"); open(A.BASE+"/audio_off","w").close(); chk(not A.enabled(), "off"); os.remove(A.BASE+"/audio_off")
chk(not A.enabled({"enabled":False}), "off conf")
# barrido
n=A.sweep_orphans(["aud-webm01"]); chk(A.exists("aud-webm01") and not A.exists("aud-mp4-01") and n>=2, f"barrido {n}")
# staging caducado
os.utime(A._stage_path("aud-inc-001"),(time.time()-9999,time.time()-9999)); A.sweep_staging(); chk(not os.path.exists(A._stage_path("aud-inc-001")), "staging caducado")
# ingest local wav
w=mk("wav",2,"w.wav"); ok2,dur,e=A.ingest_file("aud-loc-001",w); chk(ok2 and 1.5<dur<2.6, f"ingest {e}")
print(f"OK {ok}  FALLOS {fail}"); shutil.rmtree(d)
sys.exit(1 if fail else 0)
