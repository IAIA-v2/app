"""Spoken confirmation of a reminder (pure logic): decides whether the person's answer is a confirmation.

Conservative criterion: only a SHORT phrase, with no negation or doubt, containing a known affirmative expression
(or a natural variant) is "yes". Noise, negative answers, questions and ambiguous phrases do NOT confirm."""
import re
import unicodedata

MAX_PARAULES = 9

# negations or postponements: if any appears, it is not confirmed (e.g. "encara no", "no ho he fet", "després", "espera")
_NEG_STRICT = re.compile(r"\b(no|ni|mai|encara|despres|mes tard|espera|espereu|deixa|deixeu|tampoc|nope|potser|quiza|quizas)\b")

# affirmative expressions (already normalized: lowercase, no accents or punctuation)
_SI = [
    r"si", r"vale", r"val", r"ok", r"okay", r"d ?acord", r"dacord", r"entes", r"entesos", r"entesa", r"enteses", r"entenc",
    r"perfecte", r"perfecto", r"molt be", r"be", r"be be", r"correcte", r"clar", r"clar que si", r"fet", r"ja esta", r"fet i fet",
    r"conforme", r"rebut", r"ho he sentit", r"ho he entes", r"ho tinc", r"ho se", r"gracies", r"de acuerdo", r"entendido",
    r"ja ho he fet", r"ja ho faig", r"ja ho he fet tot", r"ja l ho he fet", r"ja l he fet", r"ja la he feta", r"ja ho he pres",
    r"ja m ho he pres", r"ja me l he pres", r"ja me la he pres", r"ja me les he pres", r"ja me ho he pres", r"ja me l he près",
    r"ja m he pres", r"ja ho he agafat", r"ja ho he apuntat", r"ja ho he vist", r"ja ho he fet be", r"ja ho tinc", r"ja esta fet",
    r"ja ho he acabat", r"ja ho he tret", r"ja ho he mirat", r"ja m ho he menjat", r"ja m ho he begut",
]
_RE_SI = re.compile(r"^(?:(?:doncs|ah|aha|oh|va|vinga|molt be|be|clar|si|ja|gracies|per favor)\s+)*(?:" + "|".join(_SI) + r")(?:\s+(?:gracies|iaia|yaya|molt be|be|ja|tot|perfecte|doncs|ara|ja ho tinc))*$")
_RE_JA = re.compile(r"^ja\s+(?:ho|l ho|m ho|me l|me la|me les|me ho|l|la|les|els|m|ho he)\b.*\b(?:he|ha|hem|faig|tinc|esta|estan)\b")


def norm(t):
    t = unicodedata.normalize("NFKD", (t or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[’‘`´']", " ", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def is_confirmation(text):
    """True only if `text` is, unambiguously, an affirmative answer."""
    n = norm(text)
    if not n or len(n.split()) > MAX_PARAULES:
        return False
    if _NEG_STRICT.search(n):
        return False
    if _RE_SI.match(n):
        return True
    return bool(_RE_JA.match(n) and re.search(r"\b(fet|pres|feta|agafat|apuntat|vist|menjat|begut|acabat|mirat|tret|tinc|faig)\b", n))
