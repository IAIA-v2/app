"""Percentages spoken in Catalan ("setanta per cent", "vint-i-cinc", "80 %"). Pure; returns None if there is no clear number."""
import re

from .escoltat import norm

_U = {"zero": 0, "un": 1, "una": 1, "dos": 2, "dues": 2, "tres": 3, "quatre": 4, "cinc": 5, "sis": 6, "set": 7, "vuit": 8, "nou": 9,
      "deu": 10, "onze": 11, "dotze": 12, "tretze": 13, "catorze": 14, "quinze": 15, "setze": 16, "disset": 17, "divuit": 18, "dinou": 19}
_D = {"vint": 20, "trenta": 30, "quaranta": 40, "cinquanta": 50, "seixanta": 60, "setanta": 70, "vuitanta": 80, "noranta": 90}


def percentatge(text):
    """First number 0-100 in the text (digits or words), or None."""
    t = (text or "").lower()
    m = re.search(r"(\d{1,3})\s*(?:%|per\s*cent|percent)?", t)
    if m:
        v = int(m.group(1))
        return v if 0 <= v <= 100 else None
    n = norm(t.replace("-", " "))
    toks = n.split()
    i = 0
    while i < len(toks):
        w = toks[i]
        if w == "cent" or (w == "un" and i + 1 < len(toks) and toks[i + 1] == "cent"):
            return 100
        if w in _D:
            v = _D[w]
            j = i + 1
            if j < len(toks) and toks[j] == "i":      # vint-i-cinc
                j += 1
            if j < len(toks) and toks[j] in _U and 1 <= _U[toks[j]] <= 9:
                v += _U[toks[j]]
            return v
        if w in _U and not (w in ("un", "una", "set", "nou", "deu", "sis", "tres", "dos", "dues") and not _context_num(toks, i)):
            return _U[w]
        i += 1
    return None


def _context_num(toks, i):
    """"un", "set", "nou"... may be other words: they only count as a number if close to "per cent" or "volum al"."""
    rest = " ".join(toks[i:i + 4])
    return "per cent" in rest or "percent" in rest or i == len(toks) - 1 or "al " + toks[i] in " ".join(toks)
