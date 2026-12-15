"""Every queue wait code the monitor can send has its label in both locales.

``monitor_snapshot`` passes a row's ``waiting_reason_code`` through when it is one of ``WaitCode``, and the
monitor shows ``monitor.waits.<code>``. A code added to ``WaitCode`` without a label shows the bare key (G02 N12
added ``filament_wait`` / ``filament_short`` this way); this test reads the ``waits`` block of each locale.
"""

import re
from pathlib import Path
from typing import get_args

import pytest

from backend.app.services.queue_wait_reason import WaitCode

_LOCALES = Path(__file__).resolve().parents[3] / "frontend" / "src" / "i18n" / "locales"


def _wait_labels(locale: str) -> set[str]:
    text = (_LOCALES / f"{locale}.ts").read_text(encoding="utf-8")
    block = re.search(r'\n    "waits": \{\n(.*?)\n    \}', text, re.S)
    assert block, f"{locale}.ts has no monitor.waits block"
    return set(re.findall(r'^\s*"([a-z_]+)":', block.group(1), re.M))


@pytest.mark.parametrize("locale", ["en", "uk"])
def test_every_wait_code_has_a_monitor_label(locale):
    missing = sorted(set(get_args(WaitCode)) - _wait_labels(locale))
    assert not missing, f"monitor.waits in {locale}.ts lacks {missing}"


def test_the_monitor_type_names_every_wait_code():
    text = (_LOCALES.parents[1] / "features" / "monitor" / "types.ts").read_text(encoding="utf-8")
    declared = re.search(r"export type WaitCode =(.*?);", text, re.S)
    assert declared, "features/monitor/types.ts declares no WaitCode"
    missing = sorted(set(get_args(WaitCode)) - set(re.findall(r"'([a-z_]+)'", declared.group(1))))
    assert not missing, f"the frontend WaitCode lacks {missing}"
