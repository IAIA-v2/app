"""Generates the notice tones (res/so/*.wav). The "defecte" sound is the original res/avis.wav and is not generated."""
import numpy as np, wave, os
SR = 22050
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ovos_skill_iaia_recordatoris", "res", "so")
os.makedirs(out, exist_ok=True)
def tone(f, d, dec=4.0, harm=((1, 1.0),)):
    t = np.arange(int(SR * d)) / SR
    y = sum(a * np.sin(2 * np.pi * f * k * t) for k, a in harm)
    return y * np.exp(-dec * t) * np.minimum(1, t / 0.005)
def seq(parts, gap=0.0):
    segs = []
    for y in parts:
        segs += [y, np.zeros(int(SR * gap))]
    return np.concatenate(segs)
def save(name, y, peak):
    y = y / (np.abs(y).max() or 1) * peak
    with wave.open(os.path.join(out, name + ".wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((y * 32767).astype("<i2").tobytes())
def peak_of_original():
    with wave.open(os.path.join(os.path.dirname(out), "avis.wav")) as w:
        return np.abs(np.frombuffer(w.readframes(w.getnframes()), "<i2")).max() / 32767
P = peak_of_original()
save("campana", tone(880, 1.6, 3.0, ((1, 1), (2.76, .5), (5.4, .25))), P)
save("suau", seq([tone(523.25, .5, 5), tone(659.25, .5, 5), tone(783.99, .7, 4)], .05), P)
save("digital", seq([tone(1000, .12, 0) for _ in range(3)] + [tone(1400, .25, 6)], .08), P)
save("melodia", seq([tone(f, .28, 4, ((1, 1), (2, .3))) for f in (659.25, 783.99, 880, 1046.5, 880, 1046.5)], .02), P)
save("alerta", seq([tone(f, .22, 1.5, ((1, 1), (3, .2))) for f in (880, 660, 880, 660)], .04), P)
