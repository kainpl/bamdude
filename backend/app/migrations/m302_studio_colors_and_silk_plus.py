"""Bambu Studio's colours join the catalogue, and the PLA Silk+ colours are filed under their own line.

**PLA Silk+** (upstream 517439f85). The thirteen Bambu PLA Silk+ colours (Gold, Silver, Titan Gray, …)
were seeded under "PLA Silk", the line the AMS reports for the Dual/Tri Color silk; a single-colour
Silk+ roll reports "PLA Silk+". The RFID lookup (``color_catalog_lookup.resolve_bambu_color``)
compares that string with the catalogue's material, so a Silk+ roll arrived without a colour name,
and Configure AMS Slot showed the Silk+ palette for PLA Silk and none for PLA Silk+. A row that is
still exactly as seeded (Bambu Lab, the name, the hex, "PLA Silk") moves to "PLA Silk+", unless the
catalogue already has a Bambu "PLA Silk+" colour of that name; a row the farm edited or added stays
where it is. (Studio's own PLA Silk White is #FFFFFF too, so without that check a replay would move
it.) ``catalog_defaults`` files them under "PLA Silk+" from now
on, so a fresh install seeds them there and this step moves nothing.

**Bambu Studio's colours** (upstream #3850). Studio lists every Bambu Lab colour in
``filaments_color_codes.json``; the 167 the hand-kept ``DEFAULT_COLOR_CATALOG`` lacks (Bambu Studio
v02.09.02.62, profile version 02.09.00.89: PLA Lite, PLA Aero, PLA Tough+, the gradients and the
dual/tri-colour silk, …) are inserted as ``is_default`` rows, a roll of several stops with its
``extra_colors`` and effect. The list is frozen here; ``core/catalog_studio_colors.py`` is the
generator's current output (``scripts/generate_studio_colors.py``), which «Reset to defaults»
writes, and a regeneration that adds colours ships them in a migration of its own. A colour the
catalogue already holds under the same manufacturer, material and name
(``catalog_defaults.color_key``: case, spacing and a space before a bracket do not count) is not
added again. Inserted once: a colour the farm deletes afterwards stays deleted.

**RFID spools without a colour name** (upstream 517439f85). A spool the AMS added
(``data_origin = 'rfid_auto'``, Bambu Lab) with an empty name is given the catalogue's name for its
hex in the line the printer reported, which the spool keeps as material + subtype ("PLA" +
"Silk+"), and the row's colour stops and effect where the spool has none. Where the line holds two
names at that hex (PLA Silk's Neon City and Midnight Blaze both start at #0047BB) the spool stays
unnamed, as the live lookup answers. A clear roll (alpha 00) is left alone, as is a spool whose
subtype the create path rewrote (Gradient, Dual Color, Tri Color): it no longer spells its reported
line. Only an empty name is filled, never one a person set.

Every part is repeat-safe, so the DEBUG replay of the latest migration changes nothing twice.
"""

import logging
import re

from sqlalchemy import Boolean, DateTime, Integer, String, column, func, insert, select, table, update

logger = logging.getLogger(__name__)

version = 302
name = "studio_colors_and_silk_plus"

#: The PLA Silk+ colours as m001 seeded them under "PLA Silk": (name, hex).
SILK_PLUS = (
    ("Gold", "#F4A925"),
    ("Silver", "#C8C8C8"),
    ("Titan Gray", "#5F6367"),
    ("Blue", "#008BDA"),
    ("Purple", "#8671CB"),
    ("Candy Red", "#D02727"),
    ("Candy Green", "#018814"),
    ("Rose Gold", "#BA9594"),
    ("Baby Blue", "#A8C6EE"),
    ("Pink", "#F7ADA6"),
    ("Mint", "#96DCB9"),
    ("Champagne", "#F3CFB2"),
    ("White", "#FFFFFF"),
)

#: Bambu Studio v02.09.02.62's Bambu Lab colours the hand-kept list lacks, frozen:
#: (manufacturer, color_name, hex_color, material, extra_colors, effect_type).
STUDIO_COLORS: tuple[tuple[str, str, str, str, str | None, str | None], ...] = (
    ("Bambu Lab", "Arctic Whisper", "#9CDBD9", "PLA Basic", "9cdbd9,ffffff", "gradient"),
    ("Bambu Lab", "Solar Breeze", "#E94B3C", "PLA Basic", "e94b3c,ffffff", "gradient"),
    ("Bambu Lab", "Ocean to Meadow", "#307FE2", "PLA Basic", "307fe2,54ff9b", "gradient"),
    ("Bambu Lab", "Pink Citrus", "#F78F77", "PLA Basic", "f78f77,e4505a", "gradient"),
    ("Bambu Lab", "Mint Lime", "#B6FF43", "PLA Basic", "b6ff43,4ec939", "gradient"),
    ("Bambu Lab", "Blueberry Bubblegum", "#6FCAEF", "PLA Basic", "6fcaef,8573dd", "gradient"),
    ("Bambu Lab", "Dusk Glare", "#CE4406", "PLA Basic", "ce4406,ed9558", "gradient"),
    ("Bambu Lab", "Cotton Candy Cloud", "#E7C1D5", "PLA Basic", "e7c1d5,8ec9e9", "gradient"),
    ("Bambu Lab", "Silver", "#EAECEB", "PLA Silk", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PLA Silk", None, None),
    ("Bambu Lab", "Pink", "#EEB1C1", "PLA Silk", None, None),
    ("Bambu Lab", "Copper", "#5E4B3C", "PLA Silk", None, None),
    ("Bambu Lab", "Gold", "#E5B03D", "PLA Silk", None, None),
    ("Bambu Lab", "Green", "#4CE4A0", "PLA Silk", None, None),
    ("Bambu Lab", "Blue", "#147BD1", "PLA Silk", None, None),
    ("Bambu Lab", "Purple", "#854CE4", "PLA Silk", None, None),
    ("Bambu Lab", "Gilded Rose", "#FF9425", "PLA Silk", "ff9425,c16784", "dual-color"),
    ("Bambu Lab", "Midnight Blaze", "#0047BB", "PLA Silk", "0047bb,7d1b49", "dual-color"),
    ("Bambu Lab", "Neon City", "#0047BB", "PLA Silk", "0047bb,bb22a3", "dual-color"),
    ("Bambu Lab", "Blue Hawaii", "#418FDE", "PLA Silk", "418fde,70c884", "dual-color"),
    ("Bambu Lab", "Velvet Eclipse (Black-Red)", "#000000", "PLA Silk", "000000,a34342", "dual-color"),
    ("Bambu Lab", "South Beach", "#F772A4", "PLA Silk", "f772a4,00918b", "gradient"),
    ("Bambu Lab", "Aurora Purple", "#7F3696", "PLA Silk", "7f3696,006ec9", "gradient"),
    ("Bambu Lab", "Dawn Radiance", "#EC984C", "PLA Silk", "ec984c,6cd4bc,a66eb9,d87694", "gradient"),
    ("Bambu Lab", "Mystic Magenta", "#720062", "PLA Silk", "720062,3a913f", "dual-color"),
    ("Bambu Lab", "Phantom Blue", "#00629B", "PLA Silk", "00629b,000000", "dual-color"),
    ("Bambu Lab", "Vermilion Red", "#DD3C22", "PLA Tough", None, None),
    ("Bambu Lab", "Pine Green", "#00482B", "PLA Tough", None, None),
    ("Bambu Lab", "Light Blue", "#0085AD", "PLA Tough", None, None),
    ("Bambu Lab", "Lavender Blue", "#6667AB", "PLA Tough", None, None),
    ("Bambu Lab", "Black", "#000000", "PLA Tough+", None, None),
    ("Bambu Lab", "Gray", "#AFB1AE", "PLA Tough+", None, None),
    ("Bambu Lab", "Silver", "#959698", "PLA Tough+", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PLA Tough+", None, None),
    ("Bambu Lab", "Orange", "#DC3A27", "PLA Tough+", None, None),
    ("Bambu Lab", "Yellow", "#F4D53F", "PLA Tough+", None, None),
    ("Bambu Lab", "Cyan", "#009BD8", "PLA Tough+", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PLA Aero", None, None),
    ("Bambu Lab", "Black", "#000000", "PLA Aero", None, None),
    ("Bambu Lab", "Gray", "#CDCECA", "PLA Aero", None, None),
    ("Bambu Lab", "UV Color Changing - White to Coral", "#FFFFFF", "PLA Dynamic", None, None),
    ("Bambu Lab", "Black", "#000000", "PLA Lite", None, None),
    ("Bambu Lab", "Gray", "#999D9D", "PLA Lite", None, None),
    ("Bambu Lab", "Dark Gray", "#8C8B8C", "PLA Lite", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PLA Lite", None, None),
    ("Bambu Lab", "Red", "#C6001A", "PLA Lite", None, None),
    ("Bambu Lab", "Orange", "#FF671F", "PLA Lite", None, None),
    ("Bambu Lab", "Yellow", "#EFE255", "PLA Lite", None, None),
    ("Bambu Lab", "Sunflower Yellow", "#FFB549", "PLA Lite", None, None),
    ("Bambu Lab", "Green", "#00BB31", "PLA Lite", None, None),
    ("Bambu Lab", "Cyan", "#4DAFDA", "PLA Lite", None, None),
    ("Bambu Lab", "Blue", "#004EA8", "PLA Lite", None, None),
    ("Bambu Lab", "Matte Beige", "#ECC3B2", "PLA Lite", None, None),
    ("Bambu Lab", "Cocoa Brown", "#745335", "PLA Lite", None, None),
    ("Bambu Lab", "Pure White", "#FFFFFF", "PLA Pure", None, None),
    ("Bambu Lab", "Absolute Black", "#000000", "PLA Pure", None, None),
    ("Bambu Lab", "Milky Pink", "#F7CED7", "PLA Pure", None, None),
    ("Bambu Lab", "Apricot", "#FFB673", "PLA Pure", None, None),
    ("Bambu Lab", "Baby Blue", "#A4DBE8", "PLA Pure", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PLA Palette", None, None),
    ("Bambu Lab", "Key", "#000000", "PLA Palette", None, None),
    ("Bambu Lab", "Magenta", "#E24585", "PLA Palette", None, None),
    ("Bambu Lab", "Yellow", "#FCE300", "PLA Palette", None, None),
    ("Bambu Lab", "Cyan", "#0090DA", "PLA Palette", None, None),
    ("Bambu Lab", "Yellow", "#FCE900", "ABS", None, None),
    ("Bambu Lab", "Beige", "#DFD1A7", "ABS", None, None),
    ("Bambu Lab", "Bambu Green", "#00AE42", "ABS", None, None),
    ("Bambu Lab", "Mint", "#7AE1BF", "ABS", None, None),
    ("Bambu Lab", "Lavender", "#7248BD", "ABS", None, None),
    ("Bambu Lab", "White", "#F5F1DD", "ASA Aero", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "ABS-GF", None, None),
    ("Bambu Lab", "Black", "#000000", "ABS-GF", None, None),
    ("Bambu Lab", "Gray", "#C6C6C6", "ABS-GF", None, None),
    ("Bambu Lab", "Red", "#E83100", "ABS-GF", None, None),
    ("Bambu Lab", "Orange", "#F48438", "ABS-GF", None, None),
    ("Bambu Lab", "Yellow", "#FFE133", "ABS-GF", None, None),
    ("Bambu Lab", "Green", "#61BF36", "ABS-GF", None, None),
    ("Bambu Lab", "Blue", "#0C3B95", "ABS-GF", None, None),
    ("Bambu Lab", "Black", "#000000", "ASA-CF", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PC", None, None),
    ("Bambu Lab", "Black", "#000000", "PC", None, None),
    ("Bambu Lab", "Clear Black", "#686865", "PC", None, None),
    ("Bambu Lab", "Black", "#000000", "PC FR", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PC FR", None, None),
    ("Bambu Lab", "Gray", "#A8A8AA", "PC FR", None, None),
    ("Bambu Lab", "Black", "#000000", "PETG Basic", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PETG Basic", None, None),
    ("Bambu Lab", "Gray", "#7F7E83", "PETG Basic", None, None),
    ("Bambu Lab", "Misty Blue", "#688197", "PETG Basic", None, None),
    ("Bambu Lab", "Red", "#D6001C", "PETG Basic", None, None),
    ("Bambu Lab", "Orange", "#FF671F", "PETG Basic", None, None),
    ("Bambu Lab", "Yellow", "#FCE300", "PETG Basic", None, None),
    ("Bambu Lab", "Dark Beige", "#DBC8B6", "PETG Basic", None, None),
    ("Bambu Lab", "Sunflower Yellow", "#FFB81C", "PETG Basic", None, None),
    ("Bambu Lab", "Green", "#009639", "PETG Basic", None, None),
    ("Bambu Lab", "Pine Green", "#034638", "PETG Basic", None, None),
    ("Bambu Lab", "Bright Green", "#97D700", "PETG Basic", None, None),
    ("Bambu Lab", "Reflex Blue", "#001489", "PETG Basic", None, None),
    ("Bambu Lab", "Navy Blue", "#0086D6", "PETG Basic", None, None),
    ("Bambu Lab", "Purple", "#8A75D1", "PETG Basic", None, None),
    ("Bambu Lab", "Hot Pink", "#F277C6", "PETG Basic", None, None),
    ("Bambu Lab", "Dark Brown", "#4F2C1D", "PETG Basic", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "PETG Matte", None, None),
    ("Bambu Lab", "Black", "#000000", "PETG Matte", None, None),
    ("Bambu Lab", "Gray", "#7F7E83", "PETG Matte", None, None),
    ("Bambu Lab", "Red", "#D6001C", "PETG Matte", None, None),
    ("Bambu Lab", "Orange", "#FF671F", "PETG Matte", None, None),
    ("Bambu Lab", "Yellow", "#FFD100", "PETG Matte", None, None),
    ("Bambu Lab", "Lime", "#C0DF16", "PETG Matte", None, None),
    ("Bambu Lab", "Avocado Green", "#BCE194", "PETG Matte", None, None),
    ("Bambu Lab", "Baby Blue", "#B9D9EB", "PETG Matte", None, None),
    ("Bambu Lab", "Cyan", "#00A9E0", "PETG Matte", None, None),
    ("Bambu Lab", "Dark Blue", "#003087", "PETG Matte", None, None),
    ("Bambu Lab", "Turquoise", "#00C7B1", "PETG Matte", None, None),
    ("Bambu Lab", "Pink", "#FABBCB", "PETG Matte", None, None),
    ("Bambu Lab", "Rose Beige", "#F0BDA5", "PETG Matte", None, None),
    ("Bambu Lab", "Violet", "#A7A4E0", "PETG Matte", None, None),
    ("Bambu Lab", "Hot Pink", "#EF4A81", "PETG Matte", None, None),
    ("Bambu Lab", "Caramel", "#BF9474", "PETG Matte", None, None),
    ("Bambu Lab", "Black", "#000000", "PA6-CF", None, None),
    ("Bambu Lab", "Black", "#000000", "PPA-CF", None, None),
    ("Bambu Lab", "White", "#EAEAE4", "PA6-GF", None, None),
    ("Bambu Lab", "Gray", "#353533", "PA6-GF", None, None),
    ("Bambu Lab", "Black", "#000000", "PA6-GF", None, None),
    ("Bambu Lab", "Orange", "#FF4800", "PA6-GF", None, None),
    ("Bambu Lab", "Yellow", "#FFCE00", "PA6-GF", None, None),
    ("Bambu Lab", "Lime", "#C5ED48", "PA6-GF", None, None),
    ("Bambu Lab", "Blue", "#75AED8", "PA6-GF", None, None),
    ("Bambu Lab", "Brown", "#5B492F", "PA6-GF", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "Support for PLA", None, None),
    ("Bambu Lab", "Green", "#C0DF16", "Support for PA/PET", None, None),
    ("Bambu Lab", "Clear", "#F0F1A8", "PVA", None, None),
    ("Bambu Lab", "Black", "#000000", "Support for PLA/PETG", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "Support for ABS", None, None),
    ("Bambu Lab", "Black", "#000000", "PET-CF", None, None),
    ("Bambu Lab", "Black", "#000000", "PPS-CF", None, None),
    ("Bambu Lab", "Black", "#101820", "TPU 95A HF", None, None),
    ("Bambu Lab", "Gray", "#898D8D", "TPU 95A HF", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "TPU 95A HF", None, None),
    ("Bambu Lab", "Red", "#C8102E", "TPU 95A HF", None, None),
    ("Bambu Lab", "Yellow", "#F3E600", "TPU 95A HF", None, None),
    ("Bambu Lab", "Blue", "#0072CE", "TPU 95A HF", None, None),
    ("Bambu Lab", "White", "#FFFFFF", "TPU for AMS", None, None),
    ("Bambu Lab", "Black", "#000000", "TPU for AMS", None, None),
    ("Bambu Lab", "Gray", "#939393", "TPU for AMS", None, None),
    ("Bambu Lab", "Red", "#ED0000", "TPU for AMS", None, None),
    ("Bambu Lab", "Yellow", "#F9EF41", "TPU for AMS", None, None),
    ("Bambu Lab", "Neon Green", "#90FF1A", "TPU for AMS", None, None),
    ("Bambu Lab", "Blue", "#5898DD", "TPU for AMS", None, None),
    ("Bambu Lab", "Quicksilver", "#9EA2A2", "TPU 90A", None, None),
    ("Bambu Lab", "Frozen", "#40B6E4", "TPU 90A", "40b6e4,ffffff", "gradient"),
    ("Bambu Lab", "Blaze", "#D21B3C", "TPU 90A", "d21b3c,f1aaa8", "gradient"),
    ("Bambu Lab", "Black", "#000000", "TPU 85A", None, None),
    ("Bambu Lab", "Rose Beige/Flesh", "#F3CFB2", "TPU 85A", None, None),
    ("Bambu Lab", "Neon Orange", "#F68B1B", "TPU 85A", None, None),
    ("Bambu Lab", "Light Cyan", "#C3E2D6", "TPU 85A", None, None),
    ("Bambu Lab", "Lime Green", "#CDEA80", "TPU 85A", None, None),
    ("Bambu Lab", "Black", "#000000", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Red", "#E4002B", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Mandarin Orange", "#FFA06A", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Lemon Yellow", "#FBDB65", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Dark Ivory", "#F1E6B2", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Dark Green", "#617354", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Grass Green", "#7CCC6C", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Cyan", "#00A3E1", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Purple", "#AD96DC", "TPU 75A(2.85mm)", None, None),
    ("Bambu Lab", "Pink", "#FABBCB", "TPU 75A(2.85mm)", None, None),
)

# The columns as they are at this step -- never the ORM models, which inherit later ones.
_catalog = table(
    "color_catalog",
    column("id", Integer),
    column("manufacturer", String),
    column("color_name", String),
    column("hex_color", String),
    column("material", String),
    column("is_default", Boolean),
    column("extra_colors", String),
    column("effect_type", String),
    column("created_at", DateTime),
)
_spool = table(
    "spool",
    column("id", Integer),
    column("material", String),
    column("subtype", String),
    column("color_name", String),
    column("rgba", String),
    column("brand", String),
    column("data_origin", String),
    column("extra_colors", String),
    column("effect_type", String),
)


def _key(manufacturer: str | None, material: str | None, color_name: str | None) -> tuple[str, str, str]:
    """``catalog_defaults.color_key`` as it is at this step."""

    def norm(value: str | None) -> str:
        return re.sub(r"\s+\(", "(", " ".join((value or "").split())).casefold()

    return norm(manufacturer), norm(material), norm(color_name)


async def upgrade(conn):
    """No schema change: ``color_catalog`` has every column it needs."""


async def seed(session_factory):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with session_factory() as db:
        silk_plus = {
            _key("Bambu Lab", "PLA Silk+", color_name)
            for (color_name,) in (
                await db.execute(select(_catalog.c.color_name).where(func.upper(_catalog.c.material) == "PLA SILK+"))
            ).all()
        }
        moved = 0
        for color_name, hex_color in SILK_PLUS:
            if _key("Bambu Lab", "PLA Silk+", color_name) in silk_plus:
                continue
            result = await db.execute(
                update(_catalog)
                .where(
                    _catalog.c.manufacturer == "Bambu Lab",
                    _catalog.c.material == "PLA Silk",
                    _catalog.c.color_name == color_name,
                    func.upper(_catalog.c.hex_color) == hex_color,
                )
                .values(material="PLA Silk+")
            )
            moved += result.rowcount or 0
        if moved:
            logger.info("m302: filed %d Bambu Lab colour(s) under PLA Silk+", moved)

        present = {
            _key(*row)
            for row in (
                await db.execute(select(_catalog.c.manufacturer, _catalog.c.material, _catalog.c.color_name))
            ).all()
        }
        rows = []
        for manufacturer, color_name, hex_color, material, extra_colors, effect_type in STUDIO_COLORS:
            key = _key(manufacturer, material, color_name)
            if key in present:
                continue
            present.add(key)
            rows.append(
                {
                    "manufacturer": manufacturer,
                    "color_name": color_name,
                    "hex_color": hex_color,
                    "material": material,
                    "is_default": True,
                    "extra_colors": extra_colors,
                    "effect_type": effect_type,
                    "created_at": now,
                }
            )
        if rows:
            await db.execute(insert(_catalog), rows)
            logger.info("m302: added %d Bambu Studio colour(s) to the catalogue", len(rows))

        spools = (
            await db.execute(
                select(_spool.c.id, _spool.c.material, _spool.c.subtype, _spool.c.rgba).where(
                    _spool.c.data_origin == "rfid_auto",
                    _spool.c.brand == "Bambu Lab",
                    (_spool.c.color_name.is_(None)) | (_spool.c.color_name == ""),
                    _spool.c.rgba.is_not(None),
                )
            )
        ).all()
        named = 0
        for spool_id, material, subtype, rgba in spools:
            if len(rgba) < 6 or (len(rgba) == 8 and rgba[6:8] == "00"):
                continue
            line = f"{material} {subtype}" if subtype else (material or "")
            entries = (
                await db.execute(
                    select(_catalog.c.color_name, _catalog.c.extra_colors, _catalog.c.effect_type)
                    .where(
                        func.upper(_catalog.c.manufacturer) == "BAMBU LAB",
                        func.upper(_catalog.c.hex_color) == f"#{rgba[:6].upper()}",
                        func.upper(_catalog.c.material) == line.upper(),
                    )
                    .order_by(_catalog.c.id)
                )
            ).all()
            if not entries or len({entry.color_name for entry in entries}) > 1:
                continue
            entry = entries[0]
            await db.execute(
                update(_spool)
                .where(_spool.c.id == spool_id)
                .values(
                    color_name=entry.color_name,
                    extra_colors=func.coalesce(_spool.c.extra_colors, entry.extra_colors),
                    effect_type=func.coalesce(_spool.c.effect_type, entry.effect_type),
                )
            )
            named += 1
        if named:
            logger.info("m302: named %d RFID-added spool(s) from the colour catalogue", named)
        await db.commit()
