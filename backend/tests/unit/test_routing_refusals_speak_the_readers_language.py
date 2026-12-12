"""A refusal, and any sentence only its requester reads, is in the language that person chose.

Owner, 2026-12-12: «той мовою яка вказана у юзера в налаштуваннях бамдуда». The
interface names the person's choice in ``X-BamDude-Language``; without one it is
the system language. A routing refusal (``filament_intake.routing_detail``) is
built in the system language where it is raised, so the boundary says it again
from its code and facts (``i18n/filament_routing.restate``); a preview is built
inside ``speaking``; what the server stores for everyone stays in the system
language.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.i18n import api_errors, set_language_cache
from backend.app.i18n.filament_routing import restate, sentence, speaking
from backend.app.services.filament_intake import routing_detail

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
REPO_ROOT = APP_ROOT.parents[1]


@pytest.fixture
def ukrainian():
    set_language_cache("uk")
    yield
    set_language_cache("en")


def _app() -> FastAPI:
    app = FastAPI()
    api_errors.install(app)

    @app.get("/unreadable")
    async def unreadable():
        raise HTTPException(422, routing_detail("source_unreadable"))

    @app.get("/not-allowed")
    async def not_allowed():
        raise HTTPException(403, routing_detail("filament_not_allowed", filament="PLA"))

    @app.get("/hand-built")
    async def hand_built():
        return api_errors.json_error(409, routing_detail("source_unreadable"))

    return app


def test_a_routing_refusal_on_an_english_system_reaches_a_ukrainian_reader_in_ukrainian():
    detail = TestClient(_app()).get("/unreadable", headers={"X-BamDude-Language": "uk"}).json()["detail"]
    assert detail == {"code": "source_unreadable", "params": {}, "message": sentence("source_unreadable", {}, "uk")}
    assert detail["message"] != sentence("source_unreadable", {}, "en")


def test_english_chosen_on_a_ukrainian_system_is_english(ukrainian):
    client = TestClient(_app())
    chosen = client.get("/unreadable", headers={"X-BamDude-Language": "en"}).json()["detail"]
    assert chosen["message"] == sentence("source_unreadable", {}, "en")
    # No choice: the system's language, as before.
    assert client.get("/unreadable").json()["detail"]["message"] == sentence("source_unreadable", {}, "uk")


def test_the_facts_are_said_again_with_the_sentence():
    detail = TestClient(_app()).get("/not-allowed", headers={"X-BamDude-Language": "uk"}).json()["detail"]
    assert detail["params"] == {"filament": "PLA"}
    assert detail["message"] == sentence("filament_not_allowed", {"filament": "PLA"}, "uk")
    assert "PLA" in detail["message"]


def test_a_hand_built_routing_refusal_too(ukrainian):
    detail = TestClient(_app()).get("/hand-built", headers={"X-BamDude-Language": "en"}).json()["detail"]
    assert detail["message"] == sentence("source_unreadable", {}, "en")


def test_only_a_routing_code_is_said_again():
    other = {"code": "not_a_routing_code", "params": {}, "message": "Printer not found"}
    assert restate(other, "uk") is None
    # …and keeps the catalogue's translation of its message.
    assert api_errors.translate_detail(other, "uk")["message"] == api_errors.translate_sentence(
        "Printer not found", "uk"
    )
    assert restate({"code": "source_unreadable", "message": "x"}, "uk") is None  # no facts: not ours


def test_a_preview_is_built_in_the_readers_language_and_nothing_else_is():
    assert routing_detail("source_unreadable")["message"] == sentence("source_unreadable", {}, "en")
    with speaking("uk"):
        assert routing_detail("source_unreadable")["message"] == sentence("source_unreadable", {}, "uk")
    assert routing_detail("source_unreadable")["message"] == sentence("source_unreadable", {}, "en")


def test_a_rack_calibration_refusal_carries_its_code_and_facts():
    from backend.app.services.direct_rack_gate import refusal_for

    detail = refusal_for("direct_rack_unsupported").detail
    assert detail["error"] == detail["code"] == "direct_rack_unsupported"
    assert restate(detail, "uk")["message"] == sentence("direct_rack_unsupported", {}, "uk")


def test_the_vp_drain_refusal_raises_english_and_keeps_the_system_language_for_the_log(ukrainian):
    from backend.app.services.virtual_printer.lifecycle import VP_DRAIN_MESSAGE, VPDrainRefused

    exc = VPDrainRefused()
    assert exc.sentence == VP_DRAIN_MESSAGE
    assert str(exc) == api_errors.translate_sentence(VP_DRAIN_MESSAGE, "uk") != VP_DRAIN_MESSAGE


# --- the guard -----------------------------------------------------------------

_TRANSLATORS = {"translate_sentence", "translate_detail"}

# Text stored for everyone: the system language, on purpose.
_STORED = {
    ("backend/app/services/virtual_printer/lifecycle.py", "VPDrainRefused.__init__"): "a Git restore logs str(exc)",
}


def _system_language_translations(tree: ast.Module) -> list[str]:
    """Qualnames of functions that hand a translator ``current_language()``, directly or through a local."""
    found: list[str] = []

    def is_system(node: ast.AST, bound: set[str]) -> bool:
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", None)) == "current_language"
        ):
            return True
        return isinstance(node, ast.Name) and node.id in bound

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{node.name}"
                bound = {
                    target.id
                    for sub in ast.walk(node)
                    if isinstance(sub, ast.Assign) and is_system(sub.value, set())
                    for target in sub.targets
                    if isinstance(target, ast.Name)
                }
                for sub in ast.walk(node):
                    if not isinstance(sub, ast.Call):
                        continue
                    name = getattr(sub.func, "id", getattr(sub.func, "attr", None))
                    if name not in _TRANSLATORS:
                        continue
                    lang = (
                        sub.args[1]
                        if len(sub.args) > 1
                        else next((k.value for k in sub.keywords if k.arg == "lang"), None)
                    )
                    if lang is not None and is_system(lang, bound):
                        found.append(qualname)
                walk(node.body, f"{qualname}.")

    walk(tree.body, "")
    return sorted(set(found))


def test_a_translator_is_given_the_readers_language():
    """``translate_sentence`` / ``translate_detail`` exist for text a request is answered with; that text
    is the requester's language (``refusal_language``). The system language is for what is stored."""
    offenders = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        for qualname in _system_language_translations(ast.parse(path.read_text(encoding="utf-8"))):
            if (rel, qualname) not in _STORED:
                offenders.append(f"{rel}::{qualname}")
    assert not offenders, offenders


def test_the_guard_sees_both_shapes():
    tree = ast.parse(
        "def direct(x):\n    return translate_sentence(x, current_language())\n"
        "class C:\n    def via_local(self, d):\n        lang = current_language()\n        return translate_detail(d, lang)\n"
        "def reader(x):\n    return translate_sentence(x, refusal_language())\n"
    )
    assert _system_language_translations(tree) == ["C.via_local", "direct"]
