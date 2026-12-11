"""Voice commands inside the mailbox (navigation). Pure: text -> command. Does not depend on the voice engine.

Returns one of: tanca, bustia, msgs, antics, primer, ultim, seguent, anterior, repeteix, rec, rec_avui, rec_proper, continua, si, no, None.
Only short and explicit commands are accepted (<= 9 words); noise or any other phrase does nothing."""
import re

from .escoltat import norm

MAX_PARAULES = 9


def _has(n, *pats):
    return any(re.search(p, n) for p in pats)


def parse(text):
    n = norm(text)
    if not n or len(n.split()) > MAX_PARAULES:
        return None
    if _has(n, r"\b(tanca|tancar|surt|sortir|prou|adeu|cancel|res mes|ja esta|deixa ho|no vull res)\b"):
        return "tanca"
    if _has(n, r"\btorna (a|al|a l)\b.*\bbustia\b", r"\b(menu|inici)\b", r"^la bustia$", r"\bobre (la|el)\b.*\bbustia\b"):
        return "bustia"
    if _has(n, r"\b(torna l a posar|torna a posar|torna a escoltar|repeteix|repetir|un altre cop|una altra vegada|de nou|torna a sentir)\b"):
        return "repeteix"
    if "recordatori" in n:
        if _has(n, r"\bavui\b"):
            return "rec_avui"
        if _has(n, r"\b(proper|proxim|seguent|primer|propers)\b"):
            return "rec_proper"
        return "rec"
    if _has(n, r"\b(antic|antics|anteriors|vells|passats)\b") and _has(n, r"missatge|audio|veu|escolta|posa"):
        return "antics"
    if _has(n, r"\b(continua|segueix|mes|i despres|els altres|la resta|continuar)\b") and not _has(n, r"missatge"):
        return "continua"
    if _has(n, r"\b(anterior|enrere|abans)\b"):
        return "anterior"
    if _has(n, r"\b(seguent|proper|proxim|despres|passa)\b"):
        return "seguent"
    if _has(n, r"\b(primer|primera)\b"):
        return "primer"
    if _has(n, r"\b(ultim|ultima|darrer|darrera|mes recent|mes nou|nou)\b") and _has(n, r"missatge|audio|veu|posa|escolta|reprodueix"):
        return "ultim"
    if _has(n, r"\bmissatges?\b|\baudios?\b|\bveu\b") and _has(n, r"\b(escolta|escoltar|reprodueix|reproduir|posa|posam|vull|sentir|els|tots|missatges)\b"):
        return "msgs"
    if _has(n, r"^(si|vale|d acord|dacord|endavant|ok|clar|perfecte|molt be|esta be|si si|si gracies)$"):
        return "si"
    if _has(n, r"^(no|no gracies|ara no|encara no)$"):
        return "no"
    return None
