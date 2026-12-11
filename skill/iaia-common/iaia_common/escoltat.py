"""Interprets the answer to "Did you listen to the message?". Pure and dependency-free (does not depend on the voice engine).

Returns 'si' | 'no' | 'repeteix' | None (ambiguous, noise or nothing). Priorities: listen again > negation > affirmation.
Only an EXPLICIT and short affirmation is accepted (not any phrase nor a fuzzy match): noise, "good morning"
or another command confirm nothing. A confirmation here does NOT count as authorization to send an audio nor as confirmation
of a reminder (other modules, other questions)."""
import re
import unicodedata

MAX_PARAULES = 9


def norm(t):
    t = unicodedata.normalize("NFKD", (t or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[’‘`´']", " ", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_REPETEIX = re.compile(r"\b(torna l a (posar|escoltar|reproduir|dir)|torna a (posar|escoltar|reproduir|sentir)|torna ho a (posar|escoltar|dir)|"
                       r"repeteix|repetir|un altre cop|una altra vegada|de nou|posa l de nou|posa m ho de nou|escolta l de nou|vull tornar a (escoltar|sentir))\b")
_NEG = re.compile(r"(^|\b)(no|encara no|cap|ni idea|ni l|mai)(\b|$)|\bno (l |ho |m ho |he |ho he |l he |ho he |entenc|entes|se)\b|\bno (he )?(sentit|escoltat|entes|pogut)\b")
_SI_CORE = [
    r"si", r"vale", r"val", r"d acord", r"dacord", r"confirmat", r"confirmo", r"entesos", r"entes", r"ok", r"okei", r"perfecte", r"correcte",
    r"molt be", r"esta be", r"clar", r"gracies", r"tot be",
    r"(ja )?(l|ho|la) he (escoltat|sentit)", r"(ja )?(l|ho) he (escoltat|sentit) (be|tot)?", r"ja (l|ho|la) (he|tinc) (escoltat|sentit)",
    r"l he (escoltat|sentit)", r"ho he (escoltat|sentit)", r"ja est(a|em) (escoltat|be)", r"ja (ho|l) he entes", r"l he entes", r"ho he entes",
]
_FILL = r"(?:doncs |ah |aha |oh |va |vinga |molt |be |clar |si |ja )*"
_TAIL = r"(?: gracies| iaia| yaya| perfecte| molt be| be| ja| tot| doncs| vale)*"
_RE_SI = re.compile(r"^" + _FILL + r"(?:" + "|".join(_SI_CORE) + r")" + _TAIL + r"$")


def decideix(text):
    n = norm(text)
    if not n or len(n.split()) > MAX_PARAULES:
        return None
    if _REPETEIX.search(n):
        return "repeteix"
    if _NEG.search(n):
        return "no"
    if _RE_SI.match(n):
        return "si"
    return None


def es_allucinacio(text, prompt, extra=("Quin missatge vols enviar?", "Has escoltat el missatge?")):
    """Whisper, faced with silence or noise, "dictates" phrases from its initial_prompt (or from the question IAIA just asked), often
        mixed. It is discarded if it is exactly one of those phrases or if almost ALL the words (>= 85 %, minimum 4) come from the prompt."""
    import re
    n = norm(text)
    if not n:
        return False
    frases = [p for p in re.split(r"(?<=[.?!])\\s+", prompt or "") if p.strip()] + list(extra)
    conegudes = {norm(p) for p in frases}
    conegudes.discard("")
    if n in conegudes:
        return True
    vocab = {w for f in conegudes for w in f.split()}
    ws = n.split()
    return len(ws) >= 4 and sum(w in vocab for w in ws) / len(ws) >= 0.85
