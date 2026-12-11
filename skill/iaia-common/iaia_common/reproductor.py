"""Playback of IAIA audios (family messages) at the general volume; the original file is NEVER modified.

It is decoded to a temporary wav (always deleted) and played with pw-play at the "audio" class gain. While playing, if the
general volume changes (voice or app), the same stream is readjusted live (pw-cli) without cutting it. Never longer than max_s seconds."""
import json
import os
import subprocess
import tempfile
import time

from . import volum


def _node_id(media_name):
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, timeout=4).stdout
        for o in json.loads(out):
            p = (o.get("info") or {}).get("props") or {}
            if p.get("node.name") == "pw-play" and p.get("media.name") in (media_name, os.path.basename(media_name)):
                return o["id"]
    except Exception:
        pass
    return None


def _set_stream_gain(nid, g):
    try:
        subprocess.run(["pw-cli", "set-param", str(nid), "Props", "{ volume: %s }" % g], capture_output=True, timeout=3)
        return True
    except Exception:
        return False


def play_file(path, cancel=None, cls="audio", max_s=75, tmp_dir=None):
    """Returns (ok, error). cancel: optional threading.Event to stop it at any moment."""
    fd, wav = tempfile.mkstemp(suffix=".wav", prefix="iaia-aud-", dir=tmp_dir)
    os.close(fd)
    proc = None
    try:
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-ac", "1", "-ar", "22050", wav],
                           capture_output=True, timeout=30)
        if r.returncode != 0:
            return False, "no es pot descodificar"
        g = volum.gain(cls)
        rev = volum.get()["rev"]
        for cmd in (["pw-play", "--volume", str(g), wav], ["aplay", "-q", wav]):
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break
            except FileNotFoundError:
                continue
        else:
            return False, "no hi ha reproductor"
        end = time.time() + max_s
        nid, tries, last_chk = None, 0, 0.0
        while proc.poll() is None:
            if (cancel is not None and cancel.is_set()) or time.time() > end:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
                return False, "aturat"
            if time.time() - last_chk > 0.4 and cmd[0] == "pw-play":      # live volume
                last_chk = time.time()
                cur = volum.get()["rev"]
                if cur != rev:
                    if nid is None and tries < 5:
                        tries += 1
                        nid = _node_id(wav)
                    if nid is not None and _set_stream_gain(nid, volum.gain(cls)):
                        rev = cur
            time.sleep(0.1)
        return proc.returncode == 0, "" if proc.returncode == 0 else "error de reproducció"
    except subprocess.TimeoutExpired:
        return False, "massa lent"
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        try:
            os.remove(wav)
        except OSError:
            pass


def mic_mute(bus):
    """Mutes the OVOS microphone (not the volume nor the sensitivity) only if it was not already muted. Returns True if we muted it."""
    from ovos_bus_client.message import Message
    try:
        r = bus.wait_for_response(Message("mycroft.mic.get_status"), "mycroft.mic.get_status.response", timeout=2)
        if r is None or r.data.get("muted"):
            return False
        bus.emit(Message("mycroft.mic.mute"))
        return True
    except Exception:
        return False


def mic_unmute(bus):
    from ovos_bus_client.message import Message
    try:
        bus.emit(Message("mycroft.mic.unmute"))
    except Exception:
        pass
