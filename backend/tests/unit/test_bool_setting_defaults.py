"""A switch nobody has saved is read the way Settings shows it.

The Settings page takes a missing row from ``AppSettings``; a service reads it through
``_get_bool_setting`` with a default of its own, ``False`` when none is named. The staggered start's
*Wait for bed to heat* was shown on and read as off, so a printer gave its place back as soon as its
print began and the limit held nobody (2026-12-29).
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

from backend.app.models.settings import Settings
from backend.app.schemas.settings import AppSettings
from backend.app.services import auto_queue_scheduler
from backend.app.services.print_scheduler import PrintScheduler

APP = Path(__file__).resolve().parents[2] / "app"


def _reads() -> list[tuple[str, str, bool]]:
    """Every ``_get_bool_setting`` call: where it is, the setting, the default it names."""
    found = []
    for path in sorted(APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "_get_bool_setting(" not in source:
            continue
        module = importlib.import_module(".".join(("backend", "app", *path.relative_to(APP).with_suffix("").parts)))
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if called != "_get_bool_setting":
                continue
            # A literal, or a constant by its name: the module's own, or one a function imports for itself.
            setting = eval(ast.unparse(node.args[1]), {**vars(auto_queue_scheduler), **vars(module)})  # noqa: S307
            default = node.args[2] if len(node.args) > 2 else None
            default = next((word.value for word in node.keywords if word.arg == "default"), default)
            where = f"{path.relative_to(APP).as_posix()}:{node.lineno}"
            found.append((where, setting, ast.literal_eval(default) if default else False))
    return found


def test_a_reader_and_the_settings_page_agree_on_an_unsaved_switch():
    reads = _reads()
    assert {"stagger_wait_for_bed", "prefer_lowest_filament"} <= {setting for _, setting, _ in reads}
    wrong = [
        f"{where}: {setting} is read as {default}, Settings shows {AppSettings.model_fields[setting].default}"
        for where, setting, default in reads
        if setting in AppSettings.model_fields and AppSettings.model_fields[setting].default is not default
    ]
    assert not wrong, "\n".join(wrong)


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "waits"), [(None, True), ("true", True), ("false", False)])
async def test_the_staggered_start_waits_for_the_bed_unless_it_was_switched_off(db_session, stored, waits):
    db_session.add(Settings(key="stagger_enabled", value="true"))
    if stored is not None:
        db_session.add(Settings(key="stagger_wait_for_bed", value=stored))
    await db_session.commit()

    _, _, _, wait_for_bed = await PrintScheduler()._get_stagger_settings(db_session)

    assert wait_for_bed is waits
