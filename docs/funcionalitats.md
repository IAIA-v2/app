# Funcionalitats de l'app

Descripció detallada del que fa cada part. El protocol exacte dels missatges és a [protocol-mqtt.md](protocol-mqtt.md).

## Estat activa / inactiva

El pont publica un batec cada 30 s a `iaia/<id>/status` (retingut). Si cau, el broker publica `online:false` (Last Will). L'app marca «Inactiva» també si passen més de 90 s sense senyal. Si és el mòbil el que no té connexió amb el servidor, es diu explícitament («El teu mòbil no està connectat») i la IAIA surt com a «Sense dades». Si el reconeixement de veu falla, surt «No pot escoltar».

## La pàgina de la persona

Si la família té una sola IAIA, l'**Inici** és directament la seva pàgina; si en té dues o més, és una llista amb una targeta per persona. L'ordre de la pàgina és:

1. **Avisos:** recordatoris que han quedat «sense confirmació» (menys els «No important»). Surten de l'Inici al cap de 48 h. **Truca-li** prepara un missatge, sense enviar-lo.
2. **Últim missatge** de la persona gran o la seva última resposta, amb la marca «Nou» a cada mòbil fins que s'ha vist.
3. **Parlar-li:** escriure o dictar, **Truca i escolta**, **Envia la teva veu** o «Només que ho digui».
4. **Missatges**, **Recordatoris** i, plegat, **Gestió** (estat del sistema, comprovació, volum, nom i eliminar).

L'avís necessita que el pont publiqui l'historial (`history_publish`). Amb **Ja me n'ocupo** tota la família veu qui se n'ocupa (guanya el primer). El botó només apareix si el pont i la skill de recordatoris de la Raspberry estan actualitzats.

## Enviar un text

L'app publica a `iaia/<id>/cmd` i el pont fa `speak` al bus d'OVOS. Respon a `iaia/<id>/ack` (`received` → `said`). Màxim 300 caràcters.

## Bluetooth

| Plataforma | Web Bluetooth en una PWA | Via d'aparellament |
|---|---|---|
| Android (Chrome) | Sí | Bluetooth o codi |
| iPhone/iPad (qualsevol navegador) | **No** (WebKit no ho implementa) | **Codi / QR** |

El **codi de sèrie** és el camí universal; el Bluetooth és un extra a Android. Falta (fase 2) un servei GATT a la Pi (BlueZ) que anunciï `IAIA-XXXX`; els UUID d'`app.js` són provisionals.

## Mode demostració

El primer cop que s'obre, l'app demana si es vol **connectar una IAIA real** o **provar la demostració**. A la demostració, una franja avisa a totes les pantalles que res no arriba a cap IAIA i les respostes són inventades.

Tria «Prova la demostració» → **Afegeix** → «Amb el codi» → «Fes servir el codi de prova». Escriu un missatge: en demo el llegeix la veu del mòbil. **Configuració → Avançat: connexió → Simulador** apaga la IAIA simulada i es veu l'estat gris «Inactiva».

## Publicar a GitHub Pages

Settings → Pages → *Deploy from a branch* → `main` / (root). Quedarà a `https://<USUARI>.github.io/<REPO>/` (HTTPS és requisit de PWA i d'MQTT segur). Instal·lació: iPhone → Compartir → «Afegeix a la pantalla d'inici»; Android → «Instal·la l'app». **Mai no es pugen credencials**: s'escriuen a Configuració i només queden al mòbil.

## Comprova que respon (ping / pong)

El botó **Comprova-ho** (dins de **Gestió**) envia `{"type":"ping"}` i espera a `ack` la resposta `{"stage":"pong","ok":true,"bus":true}`. Mesura el temps d'anada i tornada, no fa parlar la IAIA i dona error si no hi ha pong en 8 s. `bus:false` vol dir que el pont és viu però no arriba a OVOS.

## Trucada: dir, escoltar i rebre la resposta

**📞 Truca i espera resposta**:

1. L'app envia `{"type":"ask","text":...}`.
2. La IAIA diu el missatge en veu alta.
3. Es queda escoltant **una sola resposta**, sense que la persona digui «yaya».
4. El que entén l'STT torna a l'app com una bombolla sota el missatge.

Estats que veu el familiar: Enviant, Rebut, Dit, Escoltant, Ha respost o Sense resposta.

El pont no pot escoltar per si sol: parla amb la skill `ovos-skill-iaia-familia` pel bus (`iaia.familia.ask` i respostes). La skill usa `get_response()`, que només funciona si ovos-core considera la skill «propietària de la conversa», i això només passa quan se li despatxa una **intenció** (comprovat als logs i al codi d'ovos-core 3.7.5). Per això el pont, després de passar el text, envia la frase fixa «inicia la trucada de la família» com si fos una ordre de veu; la skill la rep a `trucada.intent`. La frase del pont (`TRIGGER_UTTERANCE`) i la del `.intent` han de coincidir. El que digui la persona **no arriba a l'LLM ni a altres skills**. Si la skill no està instal·lada, la IAIA diu el missatge igualment i l'app avisa que no pot escoltar.

Limitacions: la resposta només arriba a l'app si és oberta (no es guarda al broker), i la transcripció és la de l'STT, amb els seus errors. Les respostes són converses privades d'una persona gran: només comptes de la família i broker amb TLS.

## Avisos i alertes automàtiques

La IAIA envia sola a l'app, i queden a l'historial compartit:

- **⏰ Temporitzador** quan acaba (no si es cancel·la).
- **📅 Recordatori** quan arriba l'hora (esdeveniment `iaia.app.notify`).
- **⚠️ Alerta del sistema**: servei d'OVOS caigut, CPU ≥ 80 °C, disc ≥ 90 %, errors repetits d'STT/TTS, caiguda llarga d'MQTT. Una sola alerta per incidència.

Si MQTT falla, l'avís es desa a la Pi i s'envia en tornar la connexió; l'avís per veu local no en depèn. Encara no hi ha notificacions push amb l'app tancada.

## Estat del sistema i Recordatoris

- **🩺 Estat del sistema:** activa/inactiva, temperatura, RAM, emmagatzematge, serveis d'OVOS, última actualització i historial d'alertes. Es refresca cada 30 s (`status.sys`); si la IAIA és desconnectada mostra les últimes dades marcades com a **no actualitzades**.
- **📅 Recordatoris:** pendents, fets i «No hi ha recordatoris pendents». Surten del fitxer real de la Pi.

## Recordatoris: crear, editar i cancel·lar des de l'app

El botó **+** obre el formulari (motiu opcional, data, hora, repetició: *Una sola vegada, Cada dia, Cada setmana, Cada mes, Cada any, Personalitzat* i data final opcional). Cada recordatori pendent es pot **editar**, **activar/desactivar** i **cancel·lar**, també els creats per veu. Tots els familiars amb la mateixa IAIA veuen la mateixa llista.

Funciona amb la IAIA desconnectada: les operacions es desen al mòbil com a «Pendent de sincronització» i s'envien en tornar. La Raspberry és la font de veritat. Proves sense OVOS: `python3 skill/ovos-skill-iaia-recordatoris/test_ops.py`.

## Missatges de veu

L'app grava, deixa escoltar i envia àudios a la IAIA; la IAIA també grava amb el seu micròfon («Vull enviar un missatge de veu») i l'envia a l'app. Els àudios viuen a la Pi (`~/.local/share/iaia-audio/`, mai a GitHub) i viatgen per MQTT en trossos. Detall al protocol (§4.2 nonies).

## Volum general

Un sol valor (0–100 %) guardat a la Pi i aplicat a tot el que reprodueix la IAIA; es canvia per veu o des de l'app. Vegeu protocol §4.2 decies.

## Aspecte (Material You)

Material 3: colors tonals, mode clar/fosc. A **Configuració → Aparença** s'escull tema (Sistema, Clar, Fosc) i color. Les paletes són a `theme.css` i es generen amb `@material/material-color-utilities` (esquema `SchemeTonalSpot`); no s'editen a mà. Per afegir un color, es regenera el fitxer i s'afegeix a `SEEDS` d'`app.js`.

## Recàrrega automàtica

L'app es recarrega sola cada 5 minuts per agafar la versió nova i reconnectar. Només ho fa si ningú la fa servir (no durant una trucada, ni amb un missatge a mitges, ni a Configuració). Constant `AUTO_RELOAD_MS` a `app.js`.

## Pendent / pròxims passos

- Aparellament real: el codi no ha de ser alhora identificador i secret. Producció: codi d'un sol ús canviat al núvol per credencials pròpies del mòbil.
- Servei GATT Bluetooth a la Pi.
- Notificacions push quan una IAIA passi a inactiva (necessita servidor).
- Lectura de QR amb càmera i diverses persones amb accés al mateix dispositiu.
