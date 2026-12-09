"""Una sola escolta curta des d'una skill, també quan la skill comença la conversa (sense frase prèvia de la persona).

Fets de OVOS (comprovats a la Pi): get_response només rep la resposta si la skill és «converse» de la sessió; una skill que
parla pel seu compte s'hi ha d'apuntar abans i avisar el listener (sync). Sempre num_retries=0 (un sol intent, sense insistir).
"""
from ovos_bus_client.message import Message
from ovos_bus_client.session import SessionManager


def pregunta(skill, frase, apuntar=True):
    """Diu la frase (esperant que acabi) i escolta UNA resposta. Torna el text («» si no hi ha res). Pot llançar excepcions."""
    skill.speak(frase, wait=True)
    return escolta(skill, apuntar)


def escolta(skill, apuntar=True, message=None):
    m = message
    if apuntar or m is None:
        m = Message("mycroft.mic.listen", {}, {"skill_id": skill.skill_id})
        sess = SessionManager.get(m)
        sess.add_converse_handler(skill.skill_id)
        m.context["session"] = sess.serialize()
        SessionManager.sync(m)
    return (skill.get_response(num_retries=0, message=m) or "").strip()
