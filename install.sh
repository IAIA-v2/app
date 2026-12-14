#!/usr/bin/env bash
# Interactive installer for iaia-bridge (MQTT <-> OVOS) on the IAIA Raspberry Pi.
#
# Usage (as user "ovos", NOT with sudo):
#   curl -fsSL https://raw.githubusercontent.com/IAIA-v2/app/main/install.sh | bash
#   (private repository: add  -H "Authorization: Bearer <TOKEN>"  to curl and  GITHUB_TOKEN=<TOKEN>  before bash)
#   ./install.sh --uninstall      removes the service and the bridge (keeps the configuration)
#   ./install.sh --uninstall --purge   also removes the configuration and the device code
#
# What it does: checks the environment, installs paho-mqtt only if safe (dry-run), downloads the bridge,
# asks for the broker details, creates ~/.config/iaia-bridge.json (permissions 600), enables the
# systemd --user service and, at the end, shows the wifi the Pi is connected to and the pairing QR code.
set -euo pipefail

REPO_RAW="${IAIA_REPO_RAW:-https://raw.githubusercontent.com/IAIA-v2/app/main}"
VENV="${IAIA_VENV:-$HOME/.venvs/ovos}"
PY="$VENV/bin/python"
BRIDGE_DST="$HOME/iaia-bridge.py"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_DST="$UNIT_DIR/iaia-bridge.service"
CONF="$HOME/.config/iaia-bridge.json"
LOG="$HOME/.local/state/mycroft/iaia-bridge.log"
STAMP="$(date +%Y%m%d-%H%M%S)"
PROTECTED='ovos-workshop|ovos-bus-client|padacioso|ovos-core|ovos-utils|ovos-plugin-manager'

say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '\n\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# Answers are read from the terminal even if the script arrives through a pipe (curl | bash).
TTY_SRC="${IAIA_TTY:-/dev/tty}"
if ! ( : <"$TTY_SRC" ) 2>/dev/null; then die "No hay terminal interactivo. Descarga el script y ejecútalo con: bash install.sh"; fi
exec 3<"$TTY_SRC"
ask() {  # ask "text" "default_value"  -> writes the answer to REPLY
  local def="${2:-}" ans=""
  if [ -n "$def" ]; then printf '  %s [%s]: ' "$1" "$def" >&2; else printf '  %s: ' "$1" >&2; fi
  IFS= read -r ans <&3 || true
  REPLY="${ans:-$def}"
}
ask_secret() {
  local ans=""
  printf '  %s: ' "$1" >&2
  IFS= read -r -s ans <&3 || true; printf '\n' >&2
  REPLY="$ans"
}
yesno() {  # yesno "question" "s|n" -> 0 if yes
  local def="${2:-n}" ans
  ask "$1 (s/n)" "$def"; ans="$REPLY"
  case "$ans" in s|S|si|SI|Si|y|Y) return 0 ;; *) return 1 ;; esac
}

# Source of the files: local folder (if run from a clone) or download.
SRC_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
LOCAL=""; [ -n "$SRC_DIR" ] && [ -f "$SRC_DIR/bridge/iaia-bridge.py" ] && LOCAL=1
HDR=(); [ -n "${GITHUB_TOKEN:-}" ] && HDR=(-H "Authorization: Bearer $GITHUB_TOKEN")
fetch() {  # fetch path_in_repo destination
  if [ -n "$LOCAL" ]; then cp "$SRC_DIR/$1" "$2"
  else curl -fsSL "${HDR[@]}" "$REPO_RAW/$1" -o "$2" || die "No se pudo descargar $1 desde $REPO_RAW (¿repositorio privado? usa GITHUB_TOKEN)."; fi
}
backup() { [ -e "$1" ] && cp -p "$1" "$1.bak-$STAMP" && ok "Copia de seguridad: $1.bak-$STAMP" || true; }
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# ---------------------------------------------------------------- uninstall
if [ "${1:-}" = "--uninstall" ]; then
  say "Desinstalando iaia-bridge"
  if [ -z "${IAIA_NO_SERVICE:-}" ]; then
    systemctl --user disable --now iaia-bridge.service 2>/dev/null || true
  fi
  rm -f "$UNIT_DST" "$BRIDGE_DST"
  [ -z "${IAIA_NO_SERVICE:-}" ] && systemctl --user daemon-reload || true
  ok "Servicio y puente eliminados"
  if [ "${2:-}" = "--purge" ]; then rm -f "$CONF"; ok "Configuración eliminada (el código del dispositivo se perderá)"; else warn "Configuración conservada en $CONF"; fi
  exit 0
fi

# ---------------------------------------------------------------- 1. environment
say "1/6 Comprobando el entorno"
[ "$(id -u)" -ne 0 ] || die "No ejecutes este script como root ni con sudo. Usa el usuario 'ovos'."
[ -x "$PY" ] || die "No encuentro el entorno de OVOS en $VENV (¿otro usuario o ruta? usa IAIA_VENV=...)."
ok "Python de OVOS: $($PY --version 2>&1)"
"$PY" -c "import ovos_bus_client" 2>/dev/null && ok "ovos_bus_client disponible" || die "ovos_bus_client no está instalado en el entorno de OVOS."
command -v curl >/dev/null || [ -n "$LOCAL" ] || die "Falta curl."
if [ -z "${IAIA_NO_SERVICE:-}" ]; then
  systemctl --user cat ovos-messagebus.service >/dev/null 2>&1 && ok "Servicio ovos-messagebus encontrado" \
    || warn "No veo ovos-messagebus.service como servicio de usuario; el puente arrancará pero no podrá hablar hasta que OVOS esté activo."
fi

# ---------------------------------------------------------------- 2. paho-mqtt
say "2/6 Dependencia paho-mqtt"
snapshot() { uv pip freeze --python "$PY" 2>/dev/null | grep -iE "^($PROTECTED)==" | sort || true; }
if "$PY" -c "import paho.mqtt" 2>/dev/null; then
  ok "paho-mqtt ya está instalado ($("$PY" -c 'import paho.mqtt as p;print(p.__version__)'))"
else
  command -v uv >/dev/null || die "Falta 'uv' para instalar paho-mqtt de forma segura."
  warn "paho-mqtt no está instalado. Simulo la instalación primero (--dry-run)..."
  DRY="$(mktemp)"; uv pip install --python "$PY" --dry-run paho-mqtt >"$DRY" 2>&1 || { cat "$DRY"; die "El dry-run falló."; }
  sed 's/^/    /' "$DRY"
  if grep -qiE "($PROTECTED)" "$DRY"; then
    rm -f "$DRY"; die "El dry-run toca paquetes protegidos de OVOS. NO se instala nada. Revisa la salida de arriba."
  fi
  ok "El dry-run no toca ovos-workshop, ovos-bus-client, padacioso, ovos-core, ovos-utils ni ovos-plugin-manager"
  rm -f "$DRY"
  yesno "¿Instalar paho-mqtt ahora?" s || die "Instalación cancelada."
  BEFORE="$(snapshot)"
  uv pip install --python "$PY" paho-mqtt
  AFTER="$(snapshot)"
  if [ "$BEFORE" != "$AFTER" ]; then
    printf '%s\n' "ANTES:" "$BEFORE" "DESPUÉS:" "$AFTER" >&2
    die "Han cambiado versiones de paquetes protegidos. Restaura con: uv pip install --python $PY ovos-workshop==<ver> ovos-bus-client==<ver> padacioso==<ver>"
  fi
  CHECK="$(uv pip check --python "$PY" 2>&1 || true)"
  if printf '%s\n' "$CHECK" | grep -iE "workshop|bus-client|padacioso"; then warn "pip check muestra avisos sobre paquetes de OVOS (arriba)"
  else ok "pip check sin avisos sobre workshop, bus-client ni padacioso"; fi
fi

# ---------------------------------------------------------------- 3. files
say "3/6 Instalando el puente"
mkdir -p "$UNIT_DIR" "$(dirname "$LOG")" "$(dirname "$CONF")"
backup "$BRIDGE_DST"; backup "$UNIT_DST"
fetch bridge/iaia-bridge.py "$BRIDGE_DST"; chmod 755 "$BRIDGE_DST"
fetch bridge/iaia-bridge.service "$UNIT_DST"
"$PY" -c "import ast,sys;ast.parse(open(sys.argv[1]).read())" "$BRIDGE_DST" && ok "Puente instalado en $BRIDGE_DST" || die "El puente descargado no es Python válido."

# ---- 3b. listening skill (optional): required for "Call and wait for answer"
SKILL_DIR="$HOME/iaia-skill-familia"; SKILL_CHANGED=""
if yesno "¿Instalar también la skill de escucha (Iaia dice el mensaje, escucha y devuelve la respuesta)?" s; then
  mkdir -p "$SKILL_DIR/ovos_skill_iaia_familia/locale/ca-ES/intents"
  fetch skill/ovos-skill-iaia-familia/ovos_skill_iaia_familia/locale/ca-ES/intents/trucada.intent "$SKILL_DIR/ovos_skill_iaia_familia/locale/ca-ES/intents/trucada.intent"
  fetch skill/ovos-skill-iaia-familia/setup.py "$SKILL_DIR/setup.py"
  fetch skill/ovos-skill-iaia-familia/ovos_skill_iaia_familia/__init__.py "$SKILL_DIR/ovos_skill_iaia_familia/__init__.py"
  for f in "$SKILL_DIR/setup.py" "$SKILL_DIR/ovos_skill_iaia_familia/__init__.py"; do
    "$PY" -c "import ast,sys;ast.parse(open(sys.argv[1]).read())" "$f" || die "$f no es Python válido."
  done
  ok "Ficheros de la skill en $SKILL_DIR"
  if "$PY" -c "import importlib.metadata as m,sys;m.version('ovos-skill-iaia-familia')" 2>/dev/null; then
    ok "La skill ya estaba instalada (modo editable): quedan actualizados sus ficheros"
  else
    command -v uv >/dev/null || die "Falta 'uv' para instalar la skill de forma segura."
    warn "Simulo la instalación de la skill primero (--dry-run, sin dependencias)..."
    DRY="$(mktemp)"; uv pip install --python "$PY" --dry-run --no-deps -e "$SKILL_DIR" >"$DRY" 2>&1 || { cat "$DRY"; die "El dry-run de la skill falló."; }
    sed 's/^/    /' "$DRY"
    if grep -qiE "($PROTECTED)" "$DRY"; then rm -f "$DRY"; die "El dry-run de la skill toca paquetes protegidos de OVOS. NO se instala nada."; fi
    rm -f "$DRY"; ok "El dry-run solo añade la skill y no toca paquetes protegidos"
    BEFORE="$(snapshot)"
    uv pip install --python "$PY" --no-deps -e "$SKILL_DIR"
    AFTER="$(snapshot)"
    if [ "$BEFORE" != "$AFTER" ]; then printf '%s\n' "ANTES:" "$BEFORE" "DESPUÉS:" "$AFTER" >&2; die "Han cambiado versiones de paquetes protegidos."; fi
    CHECK="$(uv pip check --python "$PY" 2>&1 || true)"
    if printf '%s\n' "$CHECK" | grep -iE "workshop|bus-client|padacioso"; then warn "pip check muestra avisos sobre paquetes de OVOS (arriba)"
    else ok "pip check sin avisos sobre workshop, bus-client ni padacioso"; fi
  fi
  SKILL_CHANGED=1
  warn "Recuerda añadir $SKILL_DIR a DIRS en ~/iaia-sync.sh para que quede en el repositorio de copia."
fi

# ---------------------------------------------------------------- 4. configuration
say "4/6 Configuración del broker MQTT"
CODE=""
if [ -f "$CONF" ]; then
  CODE="$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1])).get('device_id',''))" "$CONF" 2>/dev/null || true)"
  warn "Ya existe una configuración ($CONF) con el código ${CODE:-desconocido}."
  if yesno "¿Conservarla y no preguntar de nuevo?" s; then KEEP=1; else KEEP=""; backup "$CONF"; fi
else KEEP=""; fi
# Without it the app gets no shared history nor reminders (and so no alerts). Off unless the family says yes.
ask_history() {
  echo "  La app muestra los mensajes, los recordatorios y los avisos sin confirmar solo si el puente publica el historial."
  echo "  Las conversaciones quedan retenidas en el broker: solo deben poder leerlas las cuentas de la familia."
  if yesno "¿Publicar el historial para la app?" n; then HISTORY=true; else HISTORY=false; fi
}
if [ -z "$KEEP" ]; then
  echo "  Necesitas un broker MQTT con TLS (HiveMQ Cloud, EMQX Cloud o Mosquitto propio)."
  ask "Servidor del broker (host, sin https://)" "${IAIA_HOST:-}"; HOST="$REPLY"; [ -n "$HOST" ] || die "El servidor es obligatorio."
  ask "Puerto MQTT para la Raspberry (TLS)" "8883"; PORT="$REPLY"
  case "$PORT" in ''|*[!0-9]*) die "El puerto debe ser un número." ;; esac
  yesno "¿El broker usa TLS (recomendado)?" s && TLS=true || TLS=false
  ask "Usuario del puente" ""; USER_="$REPLY"
  ask_secret "Contraseña del puente (no se muestra)"; PASS="$REPLY"
  ask "Prefijo de los temas" "iaia"; PREFIX="$REPLY"
  if [ -z "$CODE" ]; then
    CODE="$("$PY" - <<'PYEOF'
import secrets
a = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
g = lambda: "".join(secrets.choice(a) for _ in range(4))
print(f"IAIA-{g()}-{g()}")
PYEOF
)"
    ok "Código de dispositivo generado: $CODE"
  fi
  ask "Código del dispositivo (Intro para aceptar)" "$CODE"; CODE="$REPLY"
  [[ "$CODE" =~ ^IAIA-[A-Z0-9]{4}-[A-Z0-9]{4}$ ]] || die "El código debe tener el formato IAIA-XXXX-XXXX (letras mayúsculas y números)."
  ask_history
  ( umask 077
    H="$HOST" P="$PORT" T="$TLS" U="$USER_" W="$PASS" X="$PREFIX" D="$CODE" Y="$HISTORY" "$PY" - >"$CONF" <<'PYEOF'
import json, os
print(json.dumps({"host": os.environ["H"], "port": int(os.environ["P"]), "tls": os.environ["T"] == "true",
                  "username": os.environ["U"], "password": os.environ["W"],
                  "device_id": os.environ["D"], "prefix": os.environ["X"],
                  "history_publish": os.environ["Y"] == "true"}, indent=2))
PYEOF
  )
  chmod 600 "$CONF"
  "$PY" -c "import json,sys;json.load(open(sys.argv[1]))" "$CONF" && ok "Configuración guardada en $CONF (permisos 600)" || die "La configuración no es un JSON válido."
fi
# A kept configuration from before this question gets it now
if [ -n "$KEEP" ] && ! "$PY" -c "import json,sys;sys.exit('history_publish' not in json.load(open(sys.argv[1])))" "$CONF"; then
  ask_history
  backup "$CONF"
  Y="$HISTORY" "$PY" -c "import json,os,sys;p=sys.argv[1];c=json.load(open(p));c['history_publish']=os.environ['Y']=='true';open(p,'w').write(json.dumps(c,indent=2))" "$CONF"
  chmod 600 "$CONF"
  ok "Historial para la app: $HISTORY"
fi
HOST="$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1]))['host'])" "$CONF")"
PORT="$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1]))['port'])" "$CONF")"
CODE="$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1]))['device_id'])" "$CONF")"
PREFIX="$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1])).get('prefix','iaia'))" "$CONF")"
if timeout 6 bash -c "exec 4<>/dev/tcp/$HOST/$PORT" 2>/dev/null; then ok "Se puede alcanzar $HOST:$PORT"
else warn "No se alcanza $HOST:$PORT desde la Pi (red, puerto o nombre incorrectos). El servicio se instalará igualmente."; fi

# ---------------------------------------------------------------- 5. service
say "5/6 Activando el servicio"
if [ -n "${IAIA_NO_SERVICE:-}" ]; then
  warn "IAIA_NO_SERVICE definido: no se activa systemd (modo prueba)."
else
  : >"$LOG"
  systemctl --user daemon-reload
  systemctl --user enable iaia-bridge.service && systemctl --user restart iaia-bridge.service || die "No se pudo activar el servicio. Si estás por SSH prueba: export XDG_RUNTIME_DIR=/run/user/\$(id -u)"
  for _ in $(seq 1 20); do grep -aq "Connected to broker" "$LOG" 2>/dev/null && break; sleep 1; done
  if grep -aq "Connected to broker" "$LOG" 2>/dev/null; then ok "El puente se ha conectado al broker"
  else
    warn "Todavía no veo la conexión al broker. Estado del servicio:"
    systemctl --user status iaia-bridge.service -n 15 --no-pager 2>&1 | sed 's/^/    /' || true
    tail -n 8 "$LOG" 2>/dev/null | sed 's/^/    /' || true
  fi
  if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" != "yes" ]; then
    warn "El arranque automático sin sesión abierta necesita 'linger'."
    yesno "¿Activarlo ahora con sudo?" n && sudo loginctl enable-linger "$USER" && ok "linger activado"
  fi
fi

# ---------------------------------------------------------------- 6. summary
if [ -n "$SKILL_CHANGED" ] && [ -z "${IAIA_NO_SERVICE:-}" ]; then
  warn "OVOS carga las skills al arrancar: hay que reiniciar ovos-skills para activar la skill de escucha."
  if yesno "¿Reiniciar ovos-skills ahora? (Iaia no responderá durante 40-60 s)" n; then
    systemctl --user restart ovos-skills && ok "ovos-skills reiniciado; espera 40-60 s antes de probar" || warn "No pude reiniciarlo. Hazlo tú: systemctl --user restart ovos-skills"
  else warn "Hazlo cuando quieras: systemctl --user restart ovos-skills"; fi
fi

say "6/6 Resumen"
SSID=""
if command -v nmcli >/dev/null 2>&1; then SSID="$(nmcli -t -f active,ssid dev wifi 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')"; fi
if [ -z "$SSID" ] && command -v iwgetid >/dev/null 2>&1; then SSID="$(iwgetid -r 2>/dev/null || true)"; fi
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "  Wifi (SSID):        ${SSID:-ninguna (la Pi está por cable o sin wifi)}"
echo "  IP de la Pi:        ${IP:-desconocida}"
echo "  Código del equipo:  $CODE"
echo
if ! command -v qrencode >/dev/null 2>&1; then
  warn "Para dibujar el QR hace falta el paquete 'qrencode'."
  yesno "¿Instalarlo con sudo apt?" s && sudo apt-get install -y qrencode >/dev/null && ok "qrencode instalado" || true
fi
if command -v qrencode >/dev/null 2>&1; then
  echo "  Código QR (contiene solo el código del equipo):"; echo
  qrencode -t ANSIUTF8 -m 2 "$CODE" | sed 's/^/    /'
else
  warn "Sin 'qrencode' no se puede mostrar el QR. Instálalo con: sudo apt install qrencode"
fi
echo
echo "  Siguientes pasos:"
echo "   1. En el broker, da permiso al usuario del puente sobre $PREFIX/$CODE/# y a la app solo lectura de status/ack y escritura de cmd."
echo "   2. En la app: Añadir dispositivo -> escribe el código $CODE (la lectura del QR con la cámara aún no está en la app)."
echo "   3. Log del puente: tail -f $LOG"
echo
