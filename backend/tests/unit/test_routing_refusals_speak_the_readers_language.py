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
import asyncio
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


_BACKUP_BUSY = "A backup is currently running. Wait for it to finish before restoring."
_RESTORE_BUSY = "A restore is already running"


@pytest.mark.parametrize(
    ("door", "busy", "english"),
    [
        ("run_restore", "backup", _BACKUP_BUSY),
        ("run_restore", "operation", _RESTORE_BUSY),
        ("_run_restore", "backup", _BACKUP_BUSY),
        ("_run_restore", "restore", _RESTORE_BUSY),
    ],
)
def test_a_busy_git_restore_answers_its_reader(monkeypatch, door, busy, english):
    """A restore's outcome goes to the one person who restores, a busy one too."""
    from backend.app.services import git_backup
    from backend.app.services.backup_files import exclusive_operation
    from backend.app.services.git_restore import GitRestoreService

    service = GitRestoreService()
    if busy == "backup":
        monkeypatch.setattr(type(git_backup.git_backup_service), "is_running", property(lambda _self: True))
    service._running_restore = busy == "restore"

    async def asked():
        if busy != "operation":
            return await getattr(service, door)(1, "a" * 40, [])
        async with exclusive_operation():
            return await getattr(service, door)(1, "a" * 40, [])

    token = api_errors._request_language.set("uk")
    try:
        answer = asyncio.run(asked())
    finally:
        api_errors._request_language.reset(token)
    assert answer["success"] is False
    assert answer["message"] == api_errors.translate_sentence(english, "uk") != english


# --- the guard -----------------------------------------------------------------

_TRANSLATORS = {"translate_sentence", "translate_detail"}

# Text stored or sent to everyone: the system language, on purpose.
_STORED = {
    ("backend/app/services/virtual_printer/lifecycle.py", "VPDrainRefused.__init__"): "a Git restore logs str(exc)",
    # G04 · N29: the network sender is a background worker; what it writes into label_jobs.error is
    # read by everyone who sees Recent labels, so it is stored in the system's language.
    ("backend/app/services/label_sender.py", "bad_settings_text"): "a network label job's stored failure",
    ("backend/app/services/label_sender.py", "failure_text"): "a network label job's stored failure",
    ("backend/app/services/label_sender.py", "interrupted_text"): "a network label job's stored failure",
    ("backend/app/services/background_dispatch.py", "_in_system_language"): "one broadcast for every viewer",
    ("backend/app/services/notification_service.py", "NotificationService.on_queue_job_failed"): "a notification",
    ("backend/app/services/drukarmy_news.py", "_words"): "a notification",
}


_SYSTEM_LANGUAGE = {"current_language", "get_language"}


def _system_language_translations(tree: ast.Module) -> list[str]:
    """Where a translator is handed the system language: ``current_language()`` or ``await get_language()``,
    directly, through a local (assigned or annotated, chained), inside ``x or …`` / ``… if … else …``,
    under an imported alias, at module level too (``<module>``).

    It asks translators only. A routing sentence built in the system language and put into one person's
    answer without a translator (the order plan's Continue, Assign now) is the doors' own tests' to catch.
    """
    aliases = {name: name for name in (*_SYSTEM_LANGUAGE, *_TRANSLATORS)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in aliases and alias.asname:
                    aliases[alias.asname] = alias.name
    found: set[str] = set()

    def called(node: ast.AST) -> str | None:
        if isinstance(node, ast.Await):
            node = node.value
        if isinstance(node, ast.Call):
            return aliases.get(getattr(node.func, "id", getattr(node.func, "attr", None)))
        return None

    def is_system(node: ast.AST, bound: set[str]) -> bool:
        if called(node) in _SYSTEM_LANGUAGE:
            return True
        if isinstance(node, ast.Name):
            return node.id in bound
        if isinstance(node, ast.BoolOp):
            return any(is_system(value, bound) for value in node.values)
        if isinstance(node, ast.IfExp):
            return is_system(node.body, bound) or is_system(node.orelse, bound)
        return False

    def scan(body: list[ast.stmt], qualname: str, prefix: str) -> None:
        nodes: list[ast.AST] = []
        nested: list[ast.AST] = []
        stack: list[ast.AST] = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                nested.append(node)
                continue
            nodes.append(node)
            stack.extend(ast.iter_child_nodes(node))
        bound: set[str] = set()
        grew = True
        while grew:
            grew = False
            for node in nodes:
                if isinstance(node, ast.Assign):
                    targets, value = node.targets, node.value
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    targets, value = [node.target], node.value
                else:
                    continue
                if is_system(value, bound):
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in bound:
                            bound.add(target.id)
                            grew = True
        for node in nodes:
            if isinstance(node, ast.Call) and called(node) in _TRANSLATORS:
                lang = (
                    node.args[1]
                    if len(node.args) > 1
                    else next((k.value for k in node.keywords if k.arg == "lang"), None)
                )
                if lang is not None and is_system(lang, bound):
                    found.add(qualname)
        for node in nested:
            name = f"{prefix}{node.name}"
            scan(node.body, name, f"{name}.")

    scan(tree.body, "<module>", "")
    return sorted(found)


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


def test_the_guard_sees_every_shape():
    tree = ast.parse(
        "from backend.app.i18n import current_language as system\n"
        "from backend.app.i18n.api_errors import translate_sentence as say\n"
        "AT_IMPORT = translate_sentence('x', current_language())\n"
        "def direct(x):\n    return translate_sentence(x, current_language())\n"
        "class C:\n    def via_local(self, d):\n        lang = current_language()\n        return translate_detail(d, lang)\n"
        "def chained(x):\n    first: str = current_language()\n    lang = first\n    return translate_sentence(x, lang=lang)\n"
        "def fallback(x, lang=None):\n    return translate_sentence(x, lang or current_language())\n"
        "def chosen(x, en):\n    return translate_sentence(x, 'en' if en else current_language())\n"
        "async def awaited(x):\n    return translate_sentence(x, await get_language())\n"
        "def aliased(x):\n    return say(x, system())\n"
        "def outer(x):\n    def inner():\n        return translate_sentence(x, current_language())\n    return inner\n"
        "def reader(x):\n    lang = refusal_language()\n    return translate_sentence(x, lang)\n"
    )
    assert _system_language_translations(tree) == [
        "<module>",
        "C.via_local",
        "aliased",
        "awaited",
        "chained",
        "chosen",
        "direct",
        "fallback",
        "outer.inner",
    ]
