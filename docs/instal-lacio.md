# Instal·lació

## 1. Broker MQTT (Ubuntu 22.04/24.04)

Requisits: instància amb IP fixa, nom DNS (`mqtt.<EL_TEU_DOMINI>`) i ports 22 (només la teva IP), 80, 8883 i 8884 oberts.

```bash
curl -fsSL -O https://raw.githubusercontent.com/IAIA-v2/app/main/broker/setup-mosquitto.sh
sudo bash setup-mosquitto.sh
```

Opcions: `--add-device`, `--add-app-user`, `--grant USUARI CODI`, `--remove-device CODI`, `--list`. No s'edita `/etc/mosquitto/acl` a mà.

## 2. Pont a la Raspberry Pi

Com a usuari `ovos` (sense sudo):

```bash
curl -fsSL https://raw.githubusercontent.com/IAIA-v2/app/main/install.sh | bash
```

L'instal·lador:
- fa un `--dry-run` abans d'instal·lar `paho-mqtt` i s'atura si tocaria paquets protegits d'OVOS;
- fa còpia (`.bak-DATA`) del que substitueix;
- desa la configuració a `~/.config/iaia-bridge.json` (permisos 600);
- activa el servei `iaia-bridge` i mostra la wifi, la IP, el codi `IAIA-XXXX-XXXX` i el QR.

Desinstal·lar: `bash install.sh --uninstall` (`--purge` esborra també la configuració).
Log: `~/.local/state/mycroft/iaia-bridge.log`.

## 3. App

Fitxers estàtics sense build. Publicació: GitHub Pages (Settings → Pages → `main` / root). Instal·lació al mòbil: iPhone → Compartir → «Afegeix a la pantalla d'inici»; Android → «Instal·la l'app». A l'app: **Configuració → Connexió real** i **Afegeix** amb el codi.

## 4. Skills d'OVOS

`install.sh` ofereix instal·lar les skills; simula la instal·lació (`--dry-run --no-deps`), comprova que no toca paquets protegits i demana reiniciar `ovos-skills` (espera 40–60 s).
