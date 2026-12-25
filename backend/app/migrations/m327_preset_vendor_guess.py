"""A vendor guessed from a preset's name leaves the database.

Until now an import that found no vendor in a local preset took the words before the material in its name, so
``A1 Mini Sunlu PETG`` was stored as a preset of the vendor *A1 Mini Sunlu*. The guess went on to the preset's
mirror row and to the family the import made, and all three offered it as a brand in the spool form.

The import no longer guesses. This clears what it had written: the column of every preset whose own settings
name no vendor, with the mirror row and the family that took it. A vendor the settings do name stays, and so does
one a cloud or a person gave a family – except ``(Undefined)``, the slicers' own word for "none", which a family of
any origin gives up. Spools keep the brand they were saved with.

The seed is repeat-safe: a cleared row is not looked at again.
"""

import json
import logging

from sqlalchemy import text

logger = logging.getLogger(__name__)

version = 327
name = "preset_vendor_guess"

# What the slicers write for a filament nobody gave a vendor; frozen here, as every value of a migration.
_UNDEFINED = "(Undefined)"


def _names_no_vendor(setting: str | None) -> bool:
    """Whether a preset's stored settings can be read and name no vendor."""
    try:
        content = json.loads(setting or "")
    except ValueError:
        return False
    if not isinstance(content, dict):
        return False
    raw = content.get("filament_vendor")
    items = raw if isinstance(raw, list) else [raw]
    return not any(isinstance(item, str) and item.strip(' "') not in ("", _UNDEFINED) for item in items)


async def upgrade(conn):
    """No schema change; see ``seed``."""


async def seed(session_factory):
    async with session_factory() as db:
        rows = (
            await db.execute(
                text("SELECT id, filament_vendor, setting FROM local_presets WHERE filament_vendor IS NOT NULL")
            )
        ).all()
        guessed = [(row.id, row.filament_vendor) for row in rows if _names_no_vendor(row.setting)]
        for preset_id, vendor in guessed:
            values = {"id": preset_id, "vendor": vendor}
            await db.execute(
                text(
                    "UPDATE user_filament_families SET vendor = NULL WHERE origin = 'local' AND vendor = :vendor "
                    "AND filament_id IN "
                    "(SELECT family_filament_id FROM user_filament_presets WHERE local_preset_id = :id)"
                ),
                values,
            )
            await db.execute(
                text("UPDATE user_filament_presets SET vendor = NULL WHERE local_preset_id = :id AND vendor = :vendor"),
                values,
            )
            await db.execute(text("UPDATE local_presets SET filament_vendor = NULL WHERE id = :id"), {"id": preset_id})
        await db.execute(
            text("UPDATE user_filament_families SET vendor = NULL WHERE vendor = :undefined"), {"undefined": _UNDEFINED}
        )
        await db.commit()
        if guessed:
            logger.info("m327: cleared a vendor guessed from the name on %d local preset(s)", len(guessed))
