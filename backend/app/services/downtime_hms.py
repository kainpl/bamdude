"""HMS codes that are not a downtime («Extended maintenance»).

A filament runout, a «device busy» refusal or a command the printer would not verify is part
of a working day: an error the printer raises with such a code opens no downtime record. The
farm keeps the list (``downtime_hms_exclusions``); m287 and m289 seed the routine ones, and what
counts as a runout is :func:`hms_errors.classify_runout_ecode`'s decision. The list is read when
a record would open: a code added later leaves the records it already opened as they are.

A pattern is the full code — 16 characters for an ``hms[]`` entry, 8 for a ``print_error`` —
of ``0-9A-F`` and ``?``, which stands for any one character (``07??2?0000020001`` is every AMS
slot's runout). Separators a person types (``0700_2000_0002_0001``) are dropped.

A seeded pattern has no note: the list shows the HMS catalogue's text of a code it matches
(:func:`catalogue_text`).
"""

from __future__ import annotations

import re
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.downtime import DowntimeHmsExclusion

_SHAPE = re.compile(r"^[0-9A-F?]{8}$|^[0-9A-F?]{16}$")


def normalise_pattern(raw: str) -> str:
    """The pattern as stored: no ``_`` or spaces, upper case; 8 or 16 of ``0-9A-F?`` else ``ValueError``."""
    value = (raw or "").replace("_", "").replace(" ", "").upper()
    if not _SHAPE.match(value):
        raise ValueError("An HMS pattern is 8 or 16 characters of 0-9, A-F and ?")
    return value


def matches(pattern: str, full_code: str) -> bool:
    """Whether ``full_code`` is ``pattern``: the same length, each character equal or ``?``."""
    code = full_code.upper()
    return len(pattern) == len(code) and all(p == "?" or p == c for p, c in zip(pattern, code, strict=True))


@lru_cache(maxsize=512)
def catalogue_text(pattern: str, lang: str = "en") -> str | None:
    """The HMS catalogue's text of a code ``pattern`` matches, in ``lang`` (English under a missing
    translation): the lowest matching code of the first model, by model prefix, that knows one —
    an example of what the pattern covers. None when no shipped catalogue knows a matching code."""
    from backend.app.services import hms_catalogue

    prefix = pattern.split("?", 1)[0]
    for device in hms_catalogue.shipped_devices("en"):
        catalogue = hms_catalogue.descriptions_for(device, lang)
        hits = [code for code in catalogue if code.startswith(prefix) and matches(pattern, code)]
        if hits:
            return catalogue[min(hits)]
    return None


async def excluded(db: AsyncSession, full_code: str) -> bool:
    """Whether an error with ``full_code`` is no downtime — any row of the farm's list matches it."""
    patterns = (await db.execute(select(DowntimeHmsExclusion.pattern))).scalars().all()
    return any(matches(pattern, full_code) for pattern in patterns)
