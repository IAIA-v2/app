"""A single short listen from a skill, also when the skill starts the conversation (no previous phrase from the person).

OVOS facts (checked on the Pi): get_response only receives the answer if the skill is "converse" for the session; a skill that
speaks on its own must register first and notify the listener (sync). Always num_retries=0 (one attempt, no insisting)."""
from ovos_bus_client.message import Message
from ovos_bus_client.session import SessionManager


def pregunta(skill, frase, apuntar=True):
    """Says the phrase (waiting for it to finish) and listens for ONE answer. Returns the text ("" if nothing). May raise exceptions."""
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
