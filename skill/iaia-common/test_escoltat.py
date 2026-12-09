import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from iaia_common import escoltat as E
ok = fail = 0
def chk(t, esp):
    global ok, fail
    r = E.decideix(t)
    if r == esp: ok += 1
    else: fail += 1; print("FALLA %r -> %r (esperat %r)" % (t, r, esp))
for t in ["Sí", "Vale", "D'acord", "Confirmat", "Entesos", "L'he escoltat", "Ja l'he sentit", "Perfecte", "Sí, ja l'he escoltat", "vale gràcies",
          "Ja ho he escoltat", "Sí, perfecte", "Molt bé", "Ok", "Clar"]: chk(t, "si")
for t in ["No", "Encara no", "No l'he escoltat", "No ho he entès", "No he sentit res", "No, vale", "no entenc", "No he pogut escoltar-lo"]: chk(t, "no")
for t in ["Torna'l a posar", "Repeteix", "Un altre cop", "Torna a escoltar", "No l'he entès, torna'l a posar", "Posa'l de nou"]: chk(t, "repeteix")
for t in ["", "bon dia", "quina hora és", "Quin missatge vols enviar", "Hola", "avui fa sol", "Vull enviar un missatge de veu", "envia"]: chk(t, None)
print("OK %d FALLES %d" % (ok, fail))
from iaia_common.escoltat import es_allucinacio as H
PR = "Quina data és avui? Quin temps fa a Barcelona? Posa un temporitzador de deu minuts. A dormir. Quina hora és? Vull enviar un missatge. Quin missatge vols enviar?"
bad = 0
for t, e in [("Quina hora és? Vull enviar un missatge vols enviar?", True), ("Vull enviar un missatge.", True), ("Quin missatge vols enviar", True),
             ("Hola, ja he arribat a casa i estic molt bé", False), ("Digues-li a la Anna que demà vinc a dinar", False), ("Estic bé", False),
             ("Quina data és avui? Quin temps fa a Barcelona?", True), ("", False)]:
    if H(t, PR) != e: bad += 1; print("FALLA allucinació", repr(t))
print("allucinacions:", "OK" if not bad else "FALLES %d" % bad); sys.exit(1 if bad else 0)
