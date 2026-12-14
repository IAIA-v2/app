# Guia de desenvolupament

## Preparar l'entorn

```bash
git clone https://github.com/IAIA-v2/app.git && cd app
git checkout -b dev/<el-teu-nom>
pip install pre-commit && pre-commit install
```

## Executar l'app en local

```bash
python3 -m http.server 8080   # obre http://localhost:8080
```

Mode demostració: Configuració → Avançat → Simulador (no cal broker).

## Proves

Són scripts independents que imprimeixen `OK n FALLES m`. La CI els executa tots.

```bash
(cd skill/iaia-common && python3 -I test_volum.py)
(cd skill/ovos-skill-iaia-recordatoris && PYTHONPATH=. python3 -I test_parser.py)
(cd bridge && python3 test_iaia_audio.py)
```

Els tests de `recordatoris` (`test_ops.py`, `test_confirm.py`) necessiten `ovos-bus-client`.

## Com canviar...

| Vull canviar | Toca |
|---|---|
| Aspecte de l'app | `app.css`, `theme.css` (paletes generades, no s'editen a mà) |
| Lògica de l'app | `app.js`; després incrementa `CACHE` a `sw.js` |
| Un missatge MQTT | `bridge/iaia-bridge.py`, `app.js` i `docs/protocol-mqtt.md` junts |
| Frases que entén la IAIA | `skill/*/…/locale/ca-ES/intents/*.intent` |
| Frases que diu la IAIA | Sempre en català, curtes, números i unitats en paraules |

Després de canviar una skill a la Pi: `systemctl --user restart ovos-skills` i espera 40–60 s abans de provar. Prova amb `ovos-say-to "frase en català"` i després per veu.

## Còpia de seguretat de la Pi

Els canvis aplicats a la Pi es guarden al repositori **backup** mitjançant `~/iaia-sync.sh`.
