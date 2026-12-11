# Arquitectura

## Components

| Component | On corre | Fitxers |
|---|---|---|
| PWA | Mòbil o navegador (GitHub Pages) | `index.html`, `app.js`, `app.css`, `theme.css`, `sw.js`, `manifest.webmanifest` |
| Broker MQTT | Instància al núvol (Mosquitto + TLS) | `broker/setup-mosquitto.sh` |
| Pont (`bridge`) | Raspberry Pi, servei `systemd --user` | `bridge/iaia-bridge.py`, `bridge/iaia_audio.py`, `bridge/iaia-bridge.service` |
| Skills d'OVOS | Raspberry Pi | `skill/ovos-skill-iaia-*` |
| Llibreria comuna | Raspberry Pi | `skill/iaia-common/iaia_common/` |

## Flux

1. L'app publica una ordre a `iaia/<id>/cmd`.
2. El pont (subscrit a `cmd`) la tradueix a missatges del bus d'OVOS (`speak`, o esdeveniments `iaia.*` per a les skills).
3. El pont respon a `iaia/<id>/ack` i publica l'estat a `iaia/<id>/status` (retingut, cada 30 s; Last Will quan cau).
4. L'historial comú es publica retingut a `iaia/<id>/history`.

Detall dels tòpics i camps: [protocol-mqtt.md](protocol-mqtt.md).

## Skills

| Skill | Funció |
|---|---|
| `ovos-skill-iaia-familia` | Trucades (diu i escolta una resposta), missatges de veu des de la família |
| `ovos-skill-iaia-bustia` | Missatges voluntaris de la persona gran cap a la família; bústia de veu |
| `ovos-skill-iaia-recordatoris` | Recordatoris amb repetició (parser de veu, recurrència, operacions des de l'app) |
| `ovos-skill-iaia-volum` | Volum general per veu, sincronitzat amb l'app |
| `iaia-common` | Mòduls compartits: volum, bústia, escolta, reproductor, esdeveniments |

## Decisions de disseny

- La Pi és la **font de veritat** (recordatoris, historial); l'app mostra «pendent de sincronització» mentre no hi ha confirmació.
- Només connexions sortints des de la Pi.
- El bridge no escolta per si sol: per escoltar la resposta d'una trucada necessita que la skill `familia` rebi una *intenció* (vegeu [docs/README-antic-es.md](README-antic-es.md), secció «Llamada»).
- Prioritat de la robustesa: poques coses que funcionin sempre.
