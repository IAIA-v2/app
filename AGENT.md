# AGENT.md — app (Projecte Innovació IAIA)

Instruccions per a agents d'IA (Claude Code o similar) i per a persones que contribueixen.

## Context

PWA + pont MQTT + skills d'OVOS per connectar la família amb una IAIA (assistent de veu en català per a persones grans, Raspberry Pi 5). Fonts: `README.md` i `docs/`.

## Regles

1. **Idioma:** documentació en català. Codi, comentaris, noms d'identificadors nous, missatges de log i commits en **anglès**. El que la IAIA diu en veu alta o l'app mostra a l'usuari és **català** (senzill, frases curtes, per a gent gran).
2. **Noms:** nom complet «Projecte Innovació IAIA»; nom curt **IAIA**. No barregis «Iaia Remot / Remoto».
3. **Git:** `main` protegida. Cada integrant treballa a `dev/<nom>` i obre PR. **No facis `git push` ni obris PR sense que la persona ho demani.** Els commits locals són benvinguts.
4. **Secrets:** mai claus, contrasenyes, tokens ni la URL privada del servidor LLM. Usa `<API_KEY>` i `<URL_DEL_SERVIDOR_LLM>`. Instal·la `pre-commit` (`pre-commit install`) abans de fer commits.
5. **Pi/OVOS:** mai `pip install` de paquets OVOS sense `--dry-run`; no han de baixar de versió `ovos-workshop`, `ovos-bus-client`, `padacioso`, `ovos-core`, `ovos-utils`, `ovos-plugin-manager`. Fer còpia abans d'editar fitxers dins `site-packages`.
6. **Protocol MQTT:** els tòpics `iaia/<id>/…` i els camps JSON són un contracte entre app, pont i skills. Canvis compatibles enrere, i actualitza `docs/protocol-mqtt.md`.
7. **PWA:** si canvies fitxers de l'app, incrementa `CACHE` a `sw.js` (`iaia-remoto-vNN`) perquè els mòbils rebin la versió nova.
8. **Proves:** executa els `test_*.py` afectats abans de fer commit (vegeu `docs/desenvolupament.md`).

## Ordres útils

```bash
pre-commit run --all-files
node --check app.js && node --check sw.js
ruff check bridge skill --select E9,F63,F7,F82
```
