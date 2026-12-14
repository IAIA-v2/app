# Protocolo MQTT de Iaia Remoto (v0.1)

Define los tópicos y el formato de los mensajes entre la app (PWA) y el puente de la Raspberry (`bridge/iaia-bridge.py`). Está contrastado con el código de `bridge/iaia-bridge.py`, `app.js` y `skill/ovos-skill-iaia-familia`.

## 1. Convenciones

| Elemento | Valor |
|---|---|
| Prefijo | `iaia` (configurable en el puente con `prefix`) |
| `<id>` | Código del dispositivo, formato `IAIA-XXXX-XXXX` (mayúsculas y números). Lo genera `install.sh`. |
| Codificación | JSON en UTF-8 |
| QoS | 1 en todos los mensajes |
| Retenido | Solo `status`. `cmd` y `ack` no se retienen. |
| Conexión | TLS por defecto, puerto 8883, keepalive de 30 s |
| Tiempos (`ts`) | Segundos Unix (no milisegundos) |

Tópicos:

| Tópico | Sentido | Uso |
|---|---|---|
| `iaia/<id>/status` | Pi → app | Estado y latido |
| `iaia/<id>/cmd` | app → Pi | Órdenes |
| `iaia/<id>/ack` | Pi → app | Confirmaciones y respuestas |
| `iaia/<id>/messages` | Pi → app | Mensajes que la persona mayor envía por iniciativa propia (sin llamada previa) |
| `iaia/<id>/history` | Pi → app | **Retenido.** Historial común de la IAIA, el mismo para todos los familiares vinculados |

La app se suscribe a `status`, `ack`, `messages` y `history`. El puente se suscribe a `cmd`.

## 2. `iaia/<id>/status` (retenido)

```json
{"online": true, "ts": 1731930000, "ver": "0.1"}
```

| Campo | Tipo | Descripción |
|---|---|---|
| `online` | bool | `true` si el puente está vivo **y** llega al bus de OVOS. Si el puente está vivo pero no llega a OVOS, es `false`. |
| `ts` | entero | Segundos Unix del momento de publicar |
| `ver` | texto | Versión del puente (solo en el latido normal) |

Cuándo se publica:

* Al conectar y después cada 30 s (latido).
* Al apagar el servicio de forma limpia: `{"online": false, "ts": ...}`.
* Si el puente cae sin avisar, el broker publica el Last Will: `{"online": false, "ts": ...}`. El `ts` es el de cuando se registró el Last Will, no el de la caída, y no lleva `ver`.

La app marca el dispositivo como **Inactivo** si `online` es `false` o si pasan más de 90 s desde el último `ts`.

## 3. `iaia/<id>/cmd`

Campos comunes:

(`from` es opcional en `say` y `ask`: nombre del familiar que lo envía, máx. 40 caracteres. Se guarda en el historial común.)

| Campo | Obligatorio | Descripción |
|---|---|---|
| `id` | Sí | Identificador del comando, único por envío. Se repite en todos los `ack` de ese comando. |
| `type` | Sí | `say`, `ask` o `ping` |
| `ts` | Recomendado | Segundos Unix del envío. Si está presente y difiere más de 120 s de la hora de la Pi, el comando se rechaza. Si falta, se acepta. |

### 3.1 `say`: Iaia dice un texto

```json
{"id": "a1b2", "type": "say", "text": "Hola, bon dia", "ts": 1731930000}
```

`text` es obligatorio y no puede estar vacío. Se recorta a 300 caracteres (la app ya limita el campo a 300).

### 3.2 `ask`: decir un texto y escuchar una respuesta

```json
{"id": "c3d4", "type": "ask", "text": "Has pres la medicació?", "ts": 1731930000}
```

Mismos campos que `say`. Iaia dice el texto y escucha **una sola respuesta**, sin «yaya». Necesita la skill `ovos-skill-iaia-familia`.

### 3.3 `ping`: comprobar la conexión sin hablar

```json
{"id": "e5f6", "type": "ping", "ts": 1731930000}
```

No lleva `text`. No exige que el dispositivo figure como activo.

## 4. `iaia/<id>/ack`

Todos los `ack` llevan el `id` del comando al que responden. Pueden llevar:

| Campo | Descripción |
|---|---|
| `stage` | Fase del comando (ver tablas) |
| `ok` | `true` o `false`. Ausente en fases intermedias. |
| `error` | Texto del error, solo cuando `ok` es `false` |

### 4.1 Respuestas a `say`

| Secuencia | Mensaje |
|---|---|
| 1 | `{"id":"a1b2","stage":"received"}` |
| 2 | `{"id":"a1b2","stage":"said","ok":true}` |
| Error al hablar | `{"id":"a1b2","stage":"said","ok":false,"error":"..."}` |

### 4.2 Respuestas a `ask`

| Secuencia | Mensaje |
|---|---|
| 1 | `{"id":"c3d4","stage":"received"}` |
| 2 | `{"id":"c3d4","stage":"said","ok":true}` (ha terminado de hablar) |
| 3 | `{"id":"c3d4","stage":"listening","ok":true}` (escuchando) |
| 4 | `{"id":"c3d4","stage":"reply","ok":true,"text":"Sí, ja l'he presa"}` |

`text` es la transcripción del STT. Si la persona no dice nada, `text` llega vacío. Si algo falla, el último mensaje es `{"id":"c3d4","stage":"reply","ok":false,"error":"..."}`.

Errores de `ask` que conviene conocer:

| `error` | Cuándo |
|---|---|
| `Iaia ha dicho el mensaje, pero no puede escuchar: falta instalar la skill iaia-familia.` | La skill no respondió en 4 s. Antes se envía `said` con `ok: true`. |
| `La Iaia no terminó la llamada a tiempo.` | No llegó la respuesta a tiempo |
| `Mensaje caducado` | `ts` fuera de ±120 s. No se envía `received`. |
| `Iaia ha dicho el mensaje, pero no pudo ponerse a escuchar (la orden interna no llegó a la skill).` | La skill aceptó el texto pero no recibió la intención disparadora en 8 s. Antes se envía `said` con `ok: true`. |
| Error de la skill (p. ej. `Mensaje vacío`) | La skill lo devuelve |

### 4.2 bis. `iaia/<id>/messages`: mensaje voluntario de la persona mayor

Publicado por el puente (QoS 1, no retenido) cuando la persona dice «Yaya, vull enviar un missatge» y dicta el texto. El texto es exactamente el que devuelve el STT, sin LLM.

```json
{"id": "v1a2b3c4d5", "type": "message", "source": "iaia_voluntary", "text": "Hola, avui he anat a passejar i estic molt bé", "ts": 1731930000}
```

| Campo | Descripción |
|---|---|
| `id` | Identificador del mensaje (único). La app lo devuelve en `msg_ack`. |
| `type` | `message` |
| `source` | `iaia_voluntary`: enviado voluntariamente desde IAIA. Lo distingue de las respuestas a una llamada (`ack` con `stage: reply`) y de futuras alertas automáticas. La app muestra «Missatge enviat voluntàriament des d'IAIA». |
| `text` | Texto transcrito (máx. 500 caracteres) |
| `ts` | Segundos Unix |

Confirmación de la app: al mostrar el mensaje, la app publica en `cmd`:

```json
{"id": "v1a2b3c4d5", "type": "msg_ack", "ts": 1731930002}
```

El puente espera este `msg_ack` hasta 5 s. Estados reales del envío: `published` (el broker aceptó la publicación, pero no se sabe si la app lo recibió) y `delivered` (la app confirmó). Solo en `delivered` IAIA dice «Missatge enviat.»; en `published` dice que lo ha enviado pero aún no tiene confirmación. El puente no reenvía el mismo texto en 30 s y no envía textos vacíos.

Permisos ACL necesarios: el puente (Pi) escribe en `iaia/<id>/messages`; la cuenta de la app lee `iaia/<id>/messages` y escribe en `iaia/<id>/cmd` (ya lo hacía).

### 4.2 quater. Avisos automàtics en `iaia/<id>/messages` (issue #9)

Reutilizan el mismo topic, la misma confirmación `msg_ack` y el mismo historial. Son compatibles hacia atrás: llevan los campos de un mensaje normal más `category`, y una app antigua los muestra como un mensaje más.

```json
{"id": "rc-5e0345b0f16c", "type": "alert", "source": "iaia_alert", "category": "reminder", "text": "Recordatori: tens visita al metge.", "ts": 1731930000}
```

| `category` | Cuándo | Texto de ejemplo | Icono en la app |
|---|---|---|---|
| `timer` | Un temporizador caduca (si se cancela, no hay aviso) | «El temporitzador de cinc minuts ha finalitzat.» | ⏰ Temporitzador |
| `reminder` | Llega la hora de un recordatorio | «Recordatori: tens visita al metge.» / «Tens un recordatori programat per ara.» | 📅 Recordatori |
| `system` | Error importante del sistema (ver criterios abajo) | «Alerta del sistema: la Raspberry està massa calenta (85 °C).» | ⚠️ Alerta del sistema |

Fiabilidad:
- El aviso se guarda **siempre primero** en el historial local de la Pi (`kind: "alert"`, `state: "pending"`). Si MQTT está caído se queda `pending`; al reconectar, el historial retenido se republica y los pendientes se reenvían en `messages`. Luego pasa a `published` o `delivered` (la app confirmó con `msg_ack`).
- El `id` es estable (recordatorio: `rc-<id>`; temporizador: ventana de 90 s; sistema: `sys-<clave>-<hora>`) y el puente recuerda los ya enviados (`~/.local/state/iaia-bridge/avisos-vistos.json`): un reinicio o una reentrega no genera duplicados. La app tampoco repite un `id` que ya muestra.
- El envío a la app **no bloquea** el aviso local por voz: el temporizador y el recordatorio suenan y hablan aunque no haya Internet o MQTT.

Criterios de las alertas `system` (un hilo ligero dentro del puente, cada 60 s, nada tras arrancar durante 180 s; una alerta por incidencia, un único recordatorio cada 12 h si sigue activa; se rearma tras 3 revisiones buenas):

| Clave | Condición |
|---|---|
| `svc-<servicio>` | `ovos-messagebus`, `ovos-skills`, `ovos-listener`, `ovos-audio` o `ovos-phal` inactivo 3 revisiones seguidas (3 min) |
| `temp` | CPU ≥ 80 °C durante 3 revisiones |
| `disk` | `/` ≥ 90 % lleno durante 2 revisiones |
| `stt` / `tts` | ≥ 5 líneas `ERROR` reales de reconocimiento / síntesis de voz en 10 min (no cuenta warnings ni otros errores) |
| `mqtt` | Al reconectar tras una caída de ≥ 2 min: «la connexió amb el servidor s'ha perdut durant N min i ja s'ha recuperat» |

Si la Pi está completamente apagada no puede avisar: lo detecta la app con el latido de `status` (sin latido en 90 s ⇒ «Inactivo»; el Last Will publica `online:false`).

Bus de OVOS (no pasa por MQTT):

| Mensaje | Sentido | Datos |
|---|---|---|
| `iaia.app.notify` | skill → puente | `id`, `category`, `text` |
| `ovos-skill-alerts.openvoiceos:create_timer` + diálogo `expired_timer` | alerts → puente | el puente los observa; no se modifica `ovos-skill-alerts` |
| `iaia.monitor.sim`, `iaia.monitor.mqtt_cut` | pruebas | simulaciones controladas (valor falso temporal / corte local de MQTT); no tocan el broker |

Permisos ACL: no hacen falta nuevos (mismos topics `messages` y `history`, ya autorizados).

### 4.2 quinquies. Telemetría y recordatorios para los apartados «Estat del sistema» y «Recordatoris»

**No hay topics ni permisos nuevos** (no hay que tocar la VM de Dídac): se amplían `status` y `history`, que ya estaban autorizados. Son campos opcionales: una app o un puente antiguos los ignoran.

**`iaia/<id>/status`** (retenido, cada 30 s, versión `0.2`) lleva ahora `sys`. No pasa por el historial de mensajes.

```json
{"online": true, "ts": 1796030580, "ver": "0.2", "sys": {"ts": 1796030580, "temp": 49.0,
  "ram": {"total": 8455389184, "used": 3651665920}, "disk": {"total": 30818349056, "used": 18434891776},
  "up": 4350, "svc": {"ovos-messagebus": true, "ovos-skills": true, "ovos-listener": true, "ovos-audio": true, "ovos-phal": true}}}
```

`temp` en °C; `ram` y `disk` en bytes; `up` en segundos; `svc`: `true` activo, `false` parado, `null` no se pudo comprobar. Cuando el puente cae, el Last Will sobrescribe el retenido con `{"online": false}` sin `sys`; por eso la app guarda en local los últimos datos y los muestra marcados como **no actualizados**.

**`iaia/<id>/history`** (retenido) lleva dos campos nuevos además de `items`:
- `sys`: la última telemetría (se republica cada 5 min y al apagarse el puente), para que un móvil que abre la app con la Pi desconectada tenga los últimos datos conocidos.
- `reminders`: `{"upd": <segundos Unix de la última modificación>, "items": [...]}` con los recordatorios **reales** leídos del almacén de la skill en la Pi (`recordatoris.json`), no deducidos de los mensajes.

```json
{"upd": 1796030400, "items": [
  {"id": "5e0345b0f16c", "when": "2026-11-30T17:00:00+01:00", "reason": "tens visita al metge", "state": "pending", "fired": ""},
  {"id": "6fa358c0fa29", "when": "2026-11-30T09:27:00+01:00", "reason": "", "state": "done", "fired": "2026-11-30T09:27:01+01:00"}]}
```

`state`: `pending`, `done` o `missed` (la Pi estaba apagada y pasaron más de 2 h). Pendientes por fecha; los últimos 20 realizados. El `id` es único y estable. La skill emite `iaia.reminders.changed` en el bus al crear o ejecutar un recordatorio y el puente republica en el acto (además comprueba el fichero cada 30 s por si se perdiera el evento). Todos los familiares con la misma `<id>` reciben lo mismo; otra IAIA tiene otra `<id>` y otros topics. Es solo consulta: no hay órdenes para crear, editar o cancelar desde la app.

**Historiales independientes** (el campo `items` del historial agrupa tres cupos que no se restan sitio entre sí):

| Cupo | Qué contiene | Límite | Dónde se ve en la app |
|---|---|---|---|
| Mensajes | llamadas, mensajes `say`, voluntarios y avisos de temporizador | 30, 7 días | «Missatges recents» |
| `alert`/`system` | alertas técnicas | 30, 30 días | «Estat del sistema» |
| `alert`/`reminder` | avisos de recordatorios realizados | 30, 30 días | «Recordatoris» > «Realitzats» (la app los oculta de los mensajes recientes) |

Así los avisos no reducen el número de conversaciones disponibles. Los datos ya guardados se conservan al cambiar de cupo.

### 4.2 sexies. Gestión de recordatorios desde la app (órdenes `rem`)

**Sin topics ni permisos nuevos:** las órdenes van por `iaia/<id>/cmd` (la app ya escribe) y las confirmaciones por `iaia/<id>/ack` (la Pi ya escribe). La lista confirmada sigue en `history.reminders` (ver 4.2 quinquies), con campos nuevos.

Orden (app → Pi, QoS 1). `id` = identificador único de la operación (`opid`). **No caduca por antigüedad**: viene de una cola guardada en el móvil y es idempotente.

```json
{"type":"rem","id":"opk3f9a1","op":"add","rid":"a1b2c3d4e5f6","reason":"Visita al metge","when_local":"2026-12-01T10:30",
 "rep":{"freq":"custom","unit":"weeks","interval":2,"days":[0,4],"until":"2027-03-31"},"ts":1796035000,"from":"Maria"}
```

| `op` | Campos | Efecto |
|---|---|---|
| `add` | `rid`, `reason?`, `when_local`, `rep` | Crea el recordatorio. `when_local` es hora de pared de **Europe/Madrid** (`YYYY-MM-DDTHH:MM`). |
| `edit` | `rid`, `rev`, `reason?`, `when_local?`, `rep?` | Modifica. Si `rev` no coincide con la de la Pi → `conflicte`. |
| `toggle` | `rid`, `enabled`, `rev?` | Activa/desactiva temporalmente. |
| `cancel` | `rid`, `scope` = `all` \| `one` | `all`: cancela todo; `one`: salta solo la próxima aparición de un recurrente. |
| `take` | `rid`, `from` | Un familiar **se ocupa** de un recordatorio `unconfirmed` («Ja me n'ocupo»). Gana el primero: a los demás se les responde `agafat`. No usa `rev`. |

`rep`: `{"freq":"once"}`, o `{"freq":"daily|weekly|monthly|yearly","interval":1,"until":"YYYY-MM-DD"|null}`, o `{"freq":"custom","unit":"days|weeks|months","interval":N,"days":[0..6 (lunes=0)],"until":...}`.

Respuesta (Pi → app, en `ack`): `{"id":"<opid>","stage":"rem","ok":true,"rid":"...","item":{...}}` o `{"ok":false,"error":"<código>","msg":"<texto en catalán>"}`. Códigos: `passat` (fecha ya pasada), `invalid`, `no_trobat`, `conflicte`, `ja_executat`, `agafat`, `no_disponible` (la skill no respondió: la app **reintenta**).

Fiabilidad y conflictos:
- **Raspberry = fuente de verdad.** La app no muestra un recordatorio como confirmado hasta que vuelve en `history.reminders`; mientras tanto lo muestra como «Pendent de sincronització».
- **Cola persistente en el móvil** (`localStorage`): se envía en orden cuando IAIA está activa (al recibir `status.online`, al reconectar el broker y cada 10 s). Si el móvil se cierra antes de que la Pi vuelva, la operación sigue en cola hasta que se abra la app. Limitación: la cola es del móvil que la creó; los demás familiares ven el cambio cuando la Pi lo confirma.
- **Sin duplicados:** la Pi guarda los últimos 300 `opid` aplicados y su resultado (dentro de `recordatoris.json`); una operación repetida devuelve el mismo resultado sin volver a aplicarse. Un `add` con un `rid` ya existente no crea otro.
- **Sin pisarse:** cada recordatorio lleva `rev` (sube con cada cambio). `edit`/`toggle` con `rev` antigua se rechazan con `conflicte` y la app avisa al usuario.
- Si al recuperar la conexión la fecha ya pasó, la Pi responde `passat` y la app lo muestra en un aviso rojo (no se crea).

Campos nuevos de `history.reminders.items[]`: `rep`, `enabled`, `rev`, `src` (`voice`\|`app`), `series` (id de la serie, en las apariciones realizadas), `start`, `taken_by` y `taken_at` (quién se ocupa de un `unconfirmed`). Además `history.reminders.take: true` indica que la skill admite `take`; sin él la app no muestra el botón (compatible hacia atrás). Estados: `pending`, `done`, `missed` («No realitzat»); los cancelados no se publican. Bus interno puente↔skill: `iaia.reminders.op` → `iaia.reminders.op.result`.

Comportamiento en la Pi (skill `ovos-skill-iaia-recordatoris`, un solo sistema): al llegar la hora suena el aviso, habla en catalán, avisa a la app y marca como realizado; un recurrente crea un registro «done» de esa aparición y salta a la siguiente (hora de pared de Madrid, también tras los cambios de horario de verano/invierno). Un puntual vencido más de 5 min (Pi apagada) **no suena**: queda `missed`; un recurrente salta a su próxima aparición sin reproducir las pasadas.

### 4.2 ter. `iaia/<id>/history`: historial común (retenido)

Lo publica **solo la Raspberry** (QoS 1, retenido) cada vez que cambia el historial, y de nuevo al reconectar al broker. Todos los familiares vinculados a la misma IAIA (mismo `<id>`) reciben el mismo contenido nada más suscribirse, incluso si tenían la app cerrada. Los últimos 30 mensajes; los de más de 7 días caducan.

```json
{"v": 1, "ts": 1731930100, "items": [
  {"id": "v1a2b3c4d5", "kind": "voluntary", "source": "iaia_voluntary", "text": "Hola, avui he anat a passejar", "from": "", "state": "delivered", "t": 1731930000},
  {"id": "c3d4", "kind": "call", "text": "Has pres la medicació?", "from": "Maria", "state": "replied", "reply": "Sí, ja l'he presa", "t": 1731929000},
  {"id": "a1b2", "kind": "say", "text": "Bon dia", "from": "Pau", "state": "said", "t": 1731928000}
]}
```

| Campo | Descripción |
|---|---|
| `items` | Más nuevo primero, máximo 30 |
| `kind` | `call` (llamada con respuesta), `say` (solo habla), `voluntary` (mensaje de la persona mayor), `alert` (aviso automático; lleva además `category`: `timer`, `reminder` o `system`, y `state`: `pending`, `published` o `delivered`) |
| `from` | Nombre del familiar que envió el mensaje (vacío en los voluntarios) |
| `state` | `call`: `received`, `replied`, `noreply`, `failed`. `say`: `received`, `said`, `failed`. `voluntary`: `published` o `delivered` |
| `reply` | Respuesta transcrita (solo `call`) |
| `source` | `iaia_voluntary` en los voluntarios: la app muestra «Missatge enviat voluntàriament des d'IAIA» |
| `t` | Segundos Unix |

Privacidad: contiene conversaciones. Solo debe poder leerlo cada familiar con cuenta propia y vinculado a esa IAIA, y solo la Pi puede escribir. La Pi no publica el historial salvo que `history_publish` esté activado en su configuración.

### 4.3 Respuesta a `ping`

```json
{"id": "e5f6", "stage": "pong", "ok": true, "bus": true, "ver": "0.1", "ts": 1731930001}
```

`bus: false` indica que el puente está vivo pero no llega a OVOS. Si el `ts` del ping está caducado: `{"id":"e5f6","stage":"pong","ok":false,"error":"Ping caducado"}`.

### 4.4 Errores sin fase (solo `say`)

Un `say` con `type` desconocido, `text` vacío o `ts` caducado recibe un `ack` **sin `stage`**:

```json
{"id": "a1b2", "ok": false, "error": "Comando no válido"}
{"id": "a1b2", "ok": false, "error": "Mensaje caducado"}
```

## 5. Tiempos

| Quién | Tiempo | Qué |
|---|---|---|
| App | 8 s | Esperar el `pong` de un `ping` |
| App | 45 s | Esperar el `ack` final de un `say` |
| App | 150 s | Esperar el `reply` de un `ask` |
| Puente | 4 s | La skill debe aceptar el `ask` |
| Puente | 8 s | La skill debe empezar (`started`) tras la frase disparadora |
| Puente | 45 s | Terminar de hablar |
| Puente | 60 s | Esperar la respuesta de la persona |
| Puente | 120 s | Antigüedad máxima admitida de un comando (`ts`) |
| Ambos | 30 s / 90 s | Latido / umbral de inactividad |

## 6. Protocolo interno puente ↔ skill (bus de OVOS)

Solo para `ask`. No pasa por MQTT.

| Mensaje del bus | Sentido | Datos |
|---|---|---|
| `iaia.familia.ask` | puente → skill | `id`, `text` |
| `iaia.familia.accepted` | skill → puente | `id` (texto guardado, aún no se dice) |
| *(frase disparadora)* | puente → ovos-core | `recognizer_loop:utterance` con «inicia la trucada de la família» |
| `iaia.familia.started` | skill → puente | `id` (la intención llegó a la skill) |
| `iaia.familia.cancel` | puente → skill | `id` (olvidar el texto pendiente) |
| `iaia.familia.spoken` | skill → puente | `id` |
| `iaia.familia.listening` | skill → puente | `id` |
| `iaia.familia.reply` | skill → puente | `id`, `ok`, `text` (vacío si no hubo respuesta), `error` |

El puente traduce cada uno al `ack` correspondiente (`accepted` y `started` no se reenvían a la app).

**Por qué la frase disparadora:** `get_response()` solo captura la respuesta si ovos-core considera a la skill dueña de la conversación, y eso solo ocurre cuando le despacha una intención (un evento del bus no basta). Tras `accepted`, el puente envía la frase como si fuera una orden de voz; la skill la recibe en `trucada.intent`, y desde ahí dice el texto y escucha. La frase (`TRIGGER_UTTERANCE` en el puente) y la de `locale/ca-ES/intents/trucada.intent` deben coincidir.

## 7. Límites conocidos de la v0.1

* Un comando sin `id` o ilegible se ignora, sin ningún `ack`.
* No hay deduplicación: dos comandos con el mismo `id` se ejecutan los dos.
* Las respuestas de `ask` solo llegan a la app si está abierta: `ack` no se retiene.
* El código `<id>` es a la vez identificador y secreto de acceso. Es provisional; el emparejado real está en «Pendiente» del README.
* `ver` no aparece en el Last Will.

### 4.2 septies — So del recordatori (`snd`)

Camp opcional `snd` a les operacions `add`/`edit` (`cmd {type:"rem"}`) i a cada element de `history.reminders.items`. Valors: `defecte` (el so d'abans, per defecte i per als recordatoris per veu), `campana`, `suau`, `digital`, `melodia`, `alerta`. Un valor desconegut o absent equival a `defecte`. Es desa amb el recordatori (`recordatoris.json`), es manté en reiniciar la Pi i en les repeticions (cada aparició sona amb el so de la sèrie). La Pi reprodueix `res/so/<snd>.wav` i després diu el recordatori per veu. La vista prèvia és local a l'app (`so/<id>.wav`, en cau del service worker). Sense topics ni ACL nous.

### 4.2 octies — Importància i confirmació per veu

`prio` (`normal|important|molt`) a `add`/`edit` i a cada element de `history.reminders.items`, amb `attempts`, `confirmed` (hora) i `alert`. Estats nous: `awaiting` (Pendent de confirmació), `confirmed`, `unconfirmed` (Sense confirmació). Temps (des de l'hora original, sense deriva): molt = cada 1 min, límit 5; important = cada 3, límit 15; normal = cada 5, límit 20. En cada intent la Pi fa so + motiu + pregunta + escolta curta; si la resposta és una confirmació clara, diu «D'acord, recordatori confirmat.» i para. Al límit: una sola alerta (`messages`, `type:"alert"`, `category:"reminder"`, `sub:"unconfirmed"`, `title`, `at`, id `rcu-<id>`). Cada aparició d'un recurrent té el seu estat. Sense topics ni ACL nous.

### 4.2 nonies — Mensajes de voz (audio) app ⇄ IAIA

Sin topics ni ACL nuevos: se usa `cmd` (app→Pi) y `ack` (Pi→app). Los audios se guardan en la Raspberry (`~/.local/share/iaia-audio/`, permisos 700/600, no públicos); en MQTT solo viajan en base64 por trozos y **nunca** dentro de `history`.

**Subida (app→Pi)**, un `cmd` por trozo (36000 bytes brutos ≈ 48 KB base64):
`{type:"audio", id, i, n, size, sha, data, mime, dur, from, ts}` — `sha` = SHA-256 hex del fichero completo. `{type:"audio", op:"status", id}` pregunta qué trozos faltan.
Respuesta: `ack {id, stage:"audio", ok:true, state:"received", dur[, dup:true]}` o `{ok:false, error, msg}` con `error` ∈ `invalid|too_big|corrupt|empty|too_long|busy|conflict|desactivat|incomplet(missing:[…])|desconegut`.

**Descarga (app←Pi)**: `cmd {type:"audio_get", id:<req>, aid[, need:[i…]]}` → `ack {id:<req>, stage:"audio_data", aid, i, n, data, sha, size, mime, ok}`; error `no_existeix`.

**Historial**: ítem `{id, kind:"audio", dir:"in"|"out", text:"Missatge de veu", from, dur, size, mime:"audio/mp4", state, t}`. Cuenta en el cupo de mensajes (30 / 7 días); al podarse el ítem se borra el fichero.

**Límites**: 60 s (+1,5 s), mínimo 0,5 s, 900 KB, ≤30 trozos, 6 subidas en curso, staging 10 min. Entrada webm/ogg/mp4/wav/mp3 (por magic bytes) → m4a AAC mono. `id` válido `^[A-Za-z0-9_-]{6,48}$`.
**Desactivar**: crear `~/.local/share/iaia-audio/audio_off` (o `audio.enabled:false` en la config del puente). Ids `e2e-*` no se publican en el historial.
**Reproducción en IAIA**: bus `iaia.audio.play`→`accepted`→`played`; se anuncia el remitente, se silencia el micro (`mycroft.mic.mute/unmute`) y se reproduce el audio original (`pw-play --volume 0.30`), con candado compartido `mic.lock`. 
**Grabación desde el micro de IAIA (IAIA → app, issue #15)**: ordenes de voz «Vull enviar un missatge de veu / un àudio», «Vull gravar un missatge de veu», «Envia un missatge de veu a la família» (`missatge_veu.intent`; «Vull enviar un missatge» sigue siendo el de texto). La skill familia: anuncia y pita (`~/snd/on-sfx.wav`), silencia el micro de OVOS y graba con `pw-record` (16 kHz mono, `grabacio.py`): empieza al detectar voz, acaba tras 1,8 s de silencio, máx. 60 s, si nadie habla en 8 s se abandona. Devuelve el micro (también con «stop», error o timeout). Pide confirmación: «envia/sí/vale/d'acord» envía; «escolta'l» lo reproduce; «torna a gravar» repite (máx. 3 rondas); «cancel·la/no» lo descarta; respuesta vacía o no entendida 3 veces → no se envía nada. Solo con «envia» emite `iaia.audio.out {id, path}`; el puente lo convierte (`ingest_file`), lo guarda y lo añade al historial (`dir:"out"`, `state:"sent"`), contestando `iaia.audio.out.result`. Los ficheros temporales se borran siempre. Ids `iaia-<12 hex>`. Apagado con `audio_off`.

### 4.2 decies — Volumen general, confirmación de audios y buzón (2026-12-09, app v20)

**Volumen general de IAIA** (0–100 %, por defecto 50 %, pasos de 10). Se guarda en la Pi (`~/.local/share/iaia-volum/volum.json`: `pct, rev, t, by`) y se aplica a toda la reproducción de IAIA (voz TTS, audios familiares, buzón, recordatorios/temporizadores, señales) mediante `iaia_common.volum.gain(clase)`. A 50 % cada clase suena como antes; al 100 % hay un techo seguro por clase; 0 % es el mínimo audible y se puede recuperar. No toca el micro. El `play_wav_cmdline` de OVOS es el envoltorio `iaia-play-wav`, que lee el volumen en cada reproducción; los audios en curso se reajustan en vivo (`pw-cli set-param`).
- `cmd {type:"vol", id, op:"set"|"delta"|"reset"|"get", pct|delta, from, ts}` → `ack {id, stage:"vol", ok, pct, rev}` (errores: `invalid`, `caducat` si `ts` tiene más de 120 s). Ids duplicados (QoS 1) se ignoran.
- `status.vol {pct, rev, t, by}`: la app solo muestra el valor como aplicado cuando la Pi lo confirma. Sin conexión se muestra como no actualizado.
- Por voz: «puja/baixa el volum», «posa el volum al X per cent», «quin volum tens?», «volum normal» (50 %). Bus `iaia.volum.changed`.

**Confirmación de audios**: tras reproducir un audio recibido IAIA pregunta «Has escoltat el missatge?». Estados del elemento de historial (`conf`): `pending` → `confirmed`; campos `tp` (última reproducción), `np` (nº de reproducciones), `tc` (confirmación). Reproducido ≠ confirmado. Sin respuesta queda pendiente. Interruptor: `~/.local/share/iaia-audio/confirm_off`. Eventos locales (`audio-events.jsonl`, bus `iaia.audio.played/spool`) se sincronizan con el historial aunque MQTT esté caído.

**Bústia (buzón por voz)**: skill `ovos-skill-iaia-bustia` («Obre la meva bústia», «Què tinc pendent?»…). Solo lee datos reales (historial y recordatorios), nunca modifica recordatorios. Interruptor: `bustia_off`.
