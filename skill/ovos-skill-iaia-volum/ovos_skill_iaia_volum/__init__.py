"""IAIA general volume skill. Replaces by voice the old "ovos-skill-volume" (which moved the system speaker).

A single value (iaia_common.volum, 0-100 %, 50 % = normal) applied to ALL IAIA playbacks. This skill only changes it
and says so; it touches neither the PipeWire speaker nor the microphone. The bridge (iaia-bridge) publishes it to the app on "iaia.volum.changed"."""
from ovos_bus_client.message import Message
from ovos_workshop.decorators import intent_handler
from ovos_workshop.skills import OVOSSkill

from iaia_common import nombres as NB
from iaia_common import volum as VOL


class IaiaVolumSkill(OVOSSkill):
    def _canvia(self, st_ant, st):
        """Notifies the bridge (which publishes it over MQTT to all family members)."""
        self.bus.emit(Message("iaia.volum.changed", {"pct": st["pct"], "rev": st["rev"], "by": st["by"]}))

    def _diu(self, text):
        self.speak(text, wait=True)

    @intent_handler("volum_puja.intent")
    def handle_puja(self, message):
        ant = VOL.get()
        if ant["pct"] >= 100:
            return self._diu("Ja tinc el volum al màxim, al cent per cent.")
        st = VOL.change(+VOL.STEP, by="veu")
        self._canvia(ant, st)
        self.log.info("Volume: %s -> %s (voice)", ant["pct"], st["pct"])
        self._diu(f"D'acord, he pujat el volum al {VOL.words(st['pct'])} per cent.")

    @intent_handler("volum_baixa.intent")
    def handle_baixa(self, message):
        ant = VOL.get()
        if ant["pct"] <= 0:
            return self._diu("Ja tinc el volum al mínim, al zero per cent. Pots dir «puja el volum» quan vulguis.")
        st = VOL.change(-VOL.STEP, by="veu")
        self._canvia(ant, st)
        self.log.info("Volume: %s -> %s (voice)", ant["pct"], st["pct"])
        self._diu(f"D'acord, he baixat el volum al {VOL.words(st['pct'])} per cent.")

    @intent_handler("volum_posa.intent")
    def handle_posa(self, message):
        utt = " ".join(message.data.get("utterances", [""])[:1])
        p = NB.percentatge(utt)
        if p is None:
            return self._diu("No t'he entès bé. Digues, per exemple: posa el volum al seixanta per cent.")
        ant = VOL.get()
        st = VOL.set_pct(p, by="veu")
        self._canvia(ant, st)
        self.log.info("Volume: %s -> %s (voice, '%s')", ant["pct"], st["pct"], utt[:50])
        self._diu(f"D'acord, he posat el volum al {VOL.words(st['pct'])} per cent.")

    @intent_handler("volum_consulta.intent")
    def handle_consulta(self, message):
        self._diu(f"Ara mateix tinc el volum al {VOL.words(VOL.pct())} per cent.")

    @intent_handler("volum_normal.intent")
    def handle_normal(self, message):
        ant = VOL.get()
        st = VOL.reset(by="veu")
        self._canvia(ant, st)
        self.log.info("Volume: %s -> %s (voice, normal)", ant["pct"], st["pct"])
        self._diu(f"D'acord, he posat el volum al {VOL.words(st['pct'])} per cent.")
