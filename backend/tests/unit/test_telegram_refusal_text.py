"""The bot names a door's refusal instead of a bare «failed» (upstream #3843 review).

A queue writer's routing refusal carries its own message; a door's plain sentence -- the file's
model, a file that is gone -- is said in the chat's language from the catalogue the HTTP boundary
translates with. Anything else keeps the scene's own «failed».
"""

from fastapi import HTTPException

from backend.app.i18n import t
from backend.app.services.telegram_handlers.common import NS, refusal_text

MODEL = "File was sliced for A1 and cannot be dispatched to a P1S printer"


def test_a_doors_sentence_is_said_in_the_chats_language():
    refusal = HTTPException(400, MODEL)

    assert refusal_text(refusal, "en", "queue_add.failed") == MODEL
    assert (
        refusal_text(refusal, "uk", "queue_add.failed")
        == "Файл нарізано для A1 і його не можна надіслати на принтер P1S"
    )


def test_a_routing_refusal_keeps_its_message():
    refusal = HTTPException(409, {"code": "x", "message": "Already said"})

    assert refusal_text(refusal, "uk", "queue_add.failed") == "Already said"


def test_anything_else_is_the_scenes_own_failure():
    failed = t("uk", NS, "queue_add.failed")

    assert refusal_text(HTTPException(500, "Internal"), "uk", "queue_add.failed") == failed
    assert refusal_text(RuntimeError("disk full"), "uk", "queue_add.failed") == failed
