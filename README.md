# Projecte Innovació IAIA — app (IAIA)

Aplicació web instal·lable (PWA) i pont MQTT↔OVOS que permeten a la família connectar-se amb una IAIA (l'assistent de veu en català per a persones grans, sobre Open Voice OS i una Raspberry Pi 5).

## Què fa

- Mostra si una IAIA és **activa o inactiva**.
- Envia textos que la IAIA diu en veu alta, i fa **trucades** (diu un missatge i escolta una resposta).
- Intercanvia **missatges de veu** i manté un **historial compartit** per a tota la família.
- Gestiona **recordatoris** (crear, editar, cancel·lar) i mostra l'**estat del sistema** (temperatura, RAM, serveis).
- Rep **avisos automàtics** (temporitzadors, recordatoris, alertes del sistema).

```
Mòbil (PWA)  ──wss──►  Broker MQTT (núvol)  ◄──mqtts──  bridge (Raspberry Pi)  ──►  bus d'OVOS + skills
```

La Raspberry només fa connexions sortints: no cal obrir ports al router.

## Contingut del repositori

| Carpeta / fitxer | Què és |
|---|---|
| `index.html`, `app.js`, `app.css`, `theme.css`, `sw.js`, `manifest.webmanifest` | La PWA (sense dependències ni build) |
| `bridge/` | Pont que corre a la Pi (MQTT ↔ bus d'OVOS) |
| `skill/` | Skills d'OVOS (`familia`, `bustia`, `recordatoris`, `volum`) i la llibreria comuna `iaia-common` |
| `broker/setup-mosquitto.sh` | Instal·la un broker Mosquitto amb TLS |
| `install.sh` | Instal·lador interactiu del bridge a la Pi |
| `docs/` | Documentació detallada |

## Instal·lació i execució

1. **Broker:** `sudo bash broker/setup-mosquitto.sh` en una instància Ubuntu amb IP fixa i DNS. Detalls a [docs/instal-lacio.md](docs/instal-lacio.md).
2. **Pont a la Pi** (com a usuari `ovos`, sense sudo): `bash install.sh`. Genera el codi `IAIA-XXXX-XXXX` i el QR d'aparellament.
3. **App:** es serveix com a fitxers estàtics (GitHub Pages). En local: `python3 -m http.server 8080` i obre `http://localhost:8080` (mode demostració: Configuració → Avançat → Simulador).

## Com canviar-ho

- Guia per a qui desenvolupa: [docs/desenvolupament.md](docs/desenvolupament.md).
- Proves: vegeu «Proves» a la mateixa guia (`python3 skill/iaia-common/test_volum.py`, etc.).
- Contribuir (branques `dev/<nom>`, `main` protegida, pre-commit): [docs/contribuir.md](docs/contribuir.md).
- Arquitectura: [docs/arquitectura.md](docs/arquitectura.md). Protocol MQTT: [docs/protocol-mqtt.md](docs/protocol-mqtt.md). Funcionalitats: [docs/funcionalitats.md](docs/funcionalitats.md).

## Seguretat

Mai no es pugen credencials al repositori. Les credencials del broker s'escriuen a l'app (només queden al mòbil) o a `~/.config/iaia-bridge.json` (permisos 600) a la Pi. A la documentació s'usen marcadors com `<API_KEY>` i `<URL_DEL_SERVIDOR_LLM>`.

Repositori germà: **backup** (còpia de la configuració de la Pi). Agents d'IA: vegeu [AGENT.md](AGENT.md).
