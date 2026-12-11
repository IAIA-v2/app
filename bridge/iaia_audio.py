"""IAIA voice messages: storage and chunked transfer (the bridge `iaia-bridge.py` imports it).

No OVOS or MQTT dependencies: only files and ffmpeg, so it can be tested on its own (test_iaia_audio.py).

Design (docs/protocol-mqtt.md §4.2 nonies):
  * Audios live on the Raspberry (~/.local/share/iaia-audio/files/<id>.m4a, mode 600, folder 700). Never on GitHub.
  * They travel over MQTT in chunks (base64 only in transit, never in the history). The history only carries the reference.
  * Stored format: mono 32 kbps AAC in M4A (played by Android, iPhone, PC and ffmpeg). Input: webm/opus (Android),
    mp4/aac (iPhone), ogg (Firefox), wav, mp3.
  * Switch: creating the file <base>/audio_off disables everything (rejected with a clear message); config "audio": {"enabled": false} too."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time

BASE = os.path.expanduser(os.environ.get("IAIA_AUDIO_DIR", "~/.local/share/iaia-audio"))
MAX_SECONDS = 60                 # limit per message
MAX_SECONDS_SLACK = 1.5          # encoder tolerance
MIN_SECONDS = 0.5                # shorter = empty
MAX_UPLOAD_BYTES = 900 * 1024    # maximum size of the uploaded file (60 s of opus is ~100-200 KB)
CHUNK_RAW = 36000                # bytes per chunk (base64 ≈ 48 KB)
MAX_CHUNKS = 30
MAX_STAGING = 6                  # simultaneous uploads
STAGING_TTL_S = 600              # an incomplete chunk set is discarded after 10 min
FF_TIMEOUT_S = 40
ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,48}$")

_lock = threading.Lock()
_aid_locks = {}


def _log(*a):
    print("[audio]", *a, flush=True)


def files_dir():
    return os.path.join(BASE, "files")


def staging_dir():
    return os.path.join(BASE, "tmp")


def ensure_dirs():
    for d in (BASE, files_dir(), staging_dir()):
        os.makedirs(d, mode=0o700, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass


def enabled(conf_audio=None):
    if isinstance(conf_audio, dict) and conf_audio.get("enabled") is False:
        return False
    return not os.path.exists(os.path.join(BASE, "audio_off"))


def valid_id(aid):
    return isinstance(aid, str) and bool(ID_RE.match(aid))


def path_of(aid):
    if not valid_id(aid):
        return None
    return os.path.join(files_dir(), aid + ".m4a")


def exists(aid):
    p = path_of(aid)
    return bool(p) and os.path.isfile(p) and os.path.getsize(p) > 0


def _aid_lock(aid):
    with _lock:
        return _aid_locks.setdefault(aid, threading.Lock())


def _magic_ok(head):
    return (head[:4] == b"\x1a\x45\xdf\xa3"                 # webm / matroska
            or head[:4] == b"OggS"
            or head[4:8] == b"ftyp"                          # mp4 / m4a
            or (head[:4] == b"RIFF" and head[8:12] == b"WAVE")
            or head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0))


def _probe_duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
                           capture_output=True, text=True, timeout=15)
        return float(r.stdout.strip())
    except Exception:
        return None


def convert(src, dst):
    """Converts any accepted input to mono 32 kbps M4A. Returns (ok, duration, error)."""
    try:
        with open(src, "rb") as f:
            head = f.read(16)
    except OSError as e:
        return False, 0, "No s'ha pogut llegir l'àudio."
    if not _magic_ok(head):
        return False, 0, "Format d'àudio no admès."
    tmp = dst + ".part.m4a"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file", "-i", src,
           "-t", str(MAX_SECONDS + MAX_SECONDS_SLACK), "-vn", "-map_metadata", "-1",
           "-ac", "1", "-ar", "24000", "-c:a", "aac", "-b:a", "32k", "-movflags", "+faststart", tmp]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=FF_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _rm(tmp)
        return False, 0, "L'àudio ha trigat massa a processar-se."
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) < 200:
        _rm(tmp)
        return False, 0, "L'àudio està malmès."
    dur = _probe_duration(tmp)
    if dur is None:
        _rm(tmp)
        return False, 0, "L'àudio està malmès."
    if dur < MIN_SECONDS:
        _rm(tmp)
        return False, dur, "L'àudio és buit."
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
    return True, dur, ""


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# ---------- Upload (app -> Pi) ----------
def _stage_path(aid):
    return os.path.join(staging_dir(), aid)


def sweep_staging(now=None):
    now = now or time.time()
    try:
        names = os.listdir(staging_dir())
    except OSError:
        return
    for n in names:
        p = os.path.join(staging_dir(), n)
        try:
            if now - os.path.getmtime(p) > STAGING_TTL_S:
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else _rm(p)
        except OSError:
            pass


def put_chunk(cmd):
    """Receives an upload chunk. cmd: id, i, n, data (base64), sha (sha256 of the whole file, hex), size (file bytes), mime, dur.
        Returns a dict: {"state": "partial"|"done"|"exists"|"error", ...}.
          partial: chunks missing (missing = list)   done: assembled, validated and stored (dur, size)
          exists: we already had it (not processed or played again)   error: msg in Catalan, code."""
    ensure_dirs()
    aid = cmd.get("id")
    if not valid_id(aid):
        return {"state": "error", "code": "invalid", "msg": "Identificador d'àudio no vàlid."}
    if exists(aid):
        return {"state": "exists"}
    try:
        i, n, size = int(cmd.get("i")), int(cmd.get("n")), int(cmd.get("size"))
    except (TypeError, ValueError):
        return {"state": "error", "code": "invalid", "msg": "Àudio mal format."}
    sha = str(cmd.get("sha", "")).lower()
    if not (1 <= n <= MAX_CHUNKS and 0 <= i < n and 0 < size <= MAX_UPLOAD_BYTES and re.fullmatch(r"[0-9a-f]{64}", sha)):
        return {"state": "error", "code": "too_big" if size > MAX_UPLOAD_BYTES else "invalid",
                "msg": "L'àudio és massa gran." if size > MAX_UPLOAD_BYTES else "Àudio mal format."}
    try:
        raw = base64.b64decode(cmd.get("data", ""), validate=True)
    except Exception:
        return {"state": "error", "code": "invalid", "msg": "Tros d'àudio malmès."}
    if not raw or len(raw) > CHUNK_RAW * 2:
        return {"state": "error", "code": "invalid", "msg": "Tros d'àudio no vàlid."}
    with _aid_lock(aid):
        sweep_staging()
        d = _stage_path(aid)
        if not os.path.isdir(d):
            try:
                if len(os.listdir(staging_dir())) >= MAX_STAGING:
                    return {"state": "error", "code": "busy", "msg": "La Iaia està rebent massa àudios alhora. Torna-ho a provar."}
            except OSError:
                pass
            os.makedirs(d, mode=0o700, exist_ok=True)
        meta_p = os.path.join(d, "meta.json")
        meta = {"n": n, "size": size, "sha": sha}
        if os.path.isfile(meta_p):
            try:
                old = json.load(open(meta_p))
            except Exception:
                old = None
            if old and old != meta:                      # same id, different data: they are not mixed
                return {"state": "error", "code": "conflict", "msg": "Identificador d'àudio repetit."}
        else:
            with open(meta_p, "w") as f:
                json.dump(meta, f)
        part = os.path.join(d, f"{i}.part")
        with open(part, "wb") as f:
            f.write(raw)
        os.utime(d, None)
        have = {int(x.split(".")[0]) for x in os.listdir(d) if x.endswith(".part") and x.split(".")[0].isdigit()}
        missing = [k for k in range(n) if k not in have]
        if missing:
            return {"state": "partial", "missing": missing, "have": len(have), "n": n}
        # complete: assemble and validate
        asm = os.path.join(d, "all.bin")
        h = hashlib.sha256()
        total = 0
        with open(asm, "wb") as out:
            for k in range(n):
                b = open(os.path.join(d, f"{k}.part"), "rb").read()
                total += len(b)
                h.update(b)
                out.write(b)
        if total != size or h.hexdigest() != sha:
            shutil.rmtree(d, ignore_errors=True)
            return {"state": "error", "code": "corrupt", "msg": "L'àudio ha arribat incomplet o malmès. Torna-ho a enviar."}
        ok, dur, err = convert(asm, path_of(aid))
        shutil.rmtree(d, ignore_errors=True)
        if not ok:
            code = "empty" if "buit" in err else "corrupt"
            return {"state": "error", "code": code, "msg": err}
        if dur > MAX_SECONDS + MAX_SECONDS_SLACK:
            _rm(path_of(aid))
            return {"state": "error", "code": "too_long", "msg": "L'àudio dura més de 60 segons."}
        return {"state": "done", "dur": round(dur, 1), "size": os.path.getsize(path_of(aid)), "mime": "audio/mp4"}


def missing_of(aid):
    """Chunks missing from an upload in progress (None if there is none in progress)."""
    if not valid_id(aid):
        return None
    d = _stage_path(aid)
    try:
        meta = json.load(open(os.path.join(d, "meta.json")))
        have = {int(x.split(".")[0]) for x in os.listdir(d) if x.endswith(".part") and x.split(".")[0].isdigit()}
        return [k for k in range(meta["n"]) if k not in have]
    except Exception:
        return None


# ---------- Download (Pi -> app) ----------
def read_chunks(aid):
    """List of dicts {i, n, data, sha, size, mime} of a stored audio; None if it does not exist. `sha` = sha256 of the whole file."""
    p = path_of(aid)
    if not p or not exists(aid):
        return None
    data = open(p, "rb").read()
    sha = _sha(data)
    parts = [data[k:k + CHUNK_RAW] for k in range(0, len(data), CHUNK_RAW)] or [b""]
    return [{"i": k, "n": len(parts), "data": base64.b64encode(b).decode(), "sha": sha, "size": len(data), "mime": "audio/mp4"}
            for k, b in enumerate(parts)]


# ---------- Local ingest (audio recorded by IAIA) ----------
def ingest_file(aid, src):
    """Converts a locally recorded file (wav) and stores it as a history audio. Returns (ok, dur, error)."""
    ensure_dirs()
    if not valid_id(aid):
        return False, 0, "Identificador no vàlid."
    ok, dur, err = convert(src, path_of(aid))
    if ok and dur > MAX_SECONDS + MAX_SECONDS_SLACK:
        _rm(path_of(aid))
        return False, dur, "L'àudio dura més de 60 segons."
    return ok, dur, err


# ---------- Cleanup ----------
def delete(aid):
    p = path_of(aid)
    if p:
        _rm(p)


def sweep_orphans(keep_ids):
    """Deletes the files that are no longer in the history (expired or orphaned). Only touches files/<id>.m4a in its own folder."""
    ensure_dirs()
    keep = set(keep_ids)
    n = 0
    for name in os.listdir(files_dir()):
        if name.endswith(".m4a") and name[:-4] not in keep:
            _rm(os.path.join(files_dir(), name))
            n += 1
        elif name.endswith(".part.m4a"):
            _rm(os.path.join(files_dir(), name))
    sweep_staging()
    return n
