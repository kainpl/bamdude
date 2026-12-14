"""Bambu Studio's colours join the catalogue, and Bambu PLA Silk+ has its own line (upstream #3850, 517439f85).

The generator (``scripts/generate_studio_colors.py``) writes the Bambu Lab colours of Studio's
``filaments_color_codes.json`` that the hand-kept ``DEFAULT_COLOR_CATALOG`` lacks; m302 brings them,
frozen, to an existing install, files the Silk+ colours under "PLA Silk+" and names the RFID spools
that came in without a colour name. «Reset to defaults» writes both lists.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.catalog_defaults import DEFAULT_COLOR_CATALOG, color_key, default_colors
from backend.app.core.catalog_studio_colors import STUDIO_COLOR_CATALOG
from backend.app.migrations import m001_bamdude_baseline as m001, m302_studio_colors_and_silk_plus as m302
from backend.app.models.color_catalog import ColorCatalogEntry
from backend.app.models.spool import Spool
from backend.app.services.color_catalog_lookup import resolve_bambu_color
from backend.app.utils.filament_effects import EFFECT_TYPES

REPO_ROOT = Path(__file__).resolve().parents[3]


def _generator():
    spec = importlib.util.spec_from_file_location(
        "generate_studio_colors", REPO_ROOT / "scripts" / "generate_studio_colors.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = _generator()


def _key(color) -> tuple[str, str, str]:
    return color_key(color[0], color[3], color[1])


@pytest.fixture
def factory(test_engine):
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def _rows(factory) -> dict[tuple[str, str, str], ColorCatalogEntry]:
    async with factory() as db:
        rows = (await db.execute(select(ColorCatalogEntry))).scalars().all()
    return {color_key(r.manufacturer, r.material, r.color_name): r for r in rows}


# ── the generator ────────────────────────────────────────────────────────────


def _color(fila_id, code, fila_type, name, stops, color_type="单色"):
    return {
        "fila_id": fila_id,
        "fila_color_code": code,
        "fila_type": fila_type,
        "fila_color_name": {"en": name},
        "fila_color": stops,
        "fila_color_type": color_type,
    }


@pytest.fixture
def studio(tmp_path) -> Path:
    """A Bambu Studio checkout with just enough in it."""
    root = tmp_path / "studio"
    profiles = root / "resources" / "profiles"
    (profiles / "BBL" / "filament").mkdir(parents=True)
    (profiles / "BBL.json").write_text(json.dumps({"name": "Bambu Lab", "version": "02.09.00.89"}), encoding="utf-8")
    colors = [
        _color("GFA00", "10100", "PLA Basic", "Jade White", ["#FAFAFAFF"]),  # hand-kept, hex differs
        _color("GFA00", "10602", "PLA Basic", "Blue Gray", ["#5B6579FF"]),  # the hand-kept "Blue Grey"
        _color("GFA00", "10900", "PLA Basic", "Arctic Whisper", ["#9CDBD9FF", "#FFFFFFFF"], "渐变色"),
        _color("GFA05", "13901", "PLA Silk", "Gilded Rose", ["#FF9425FF", "#C16784FF"], "多拼色"),
        _color("GFA05", "13902", "PLA Silk", "Tri Test", ["#111111FF", "#222222FF", "#333333FF"], "多拼色"),
        _color("GFA06", "13100", "PLA Silk+", "Gold", ["#F4A925FF"]),  # hand-kept under PLA Silk+
        _color("GFC00", "60103", "PC", "Transparent", ["#00000000"]),
        _color("GFU06", "56300", "TPU 75A (2.85mm)", "Mandarin Orange", ["#ffa06aFF"]),
    ]
    (profiles / "BBL" / "filament" / "filaments_color_codes.json").write_text(
        json.dumps({"data": colors}, ensure_ascii=False), encoding="utf-8"
    )
    return root


class TestTheGenerator:
    def test_only_colours_the_hand_kept_list_lacks_come_out(self, studio):
        colors, skipped = gen.studio_colors(studio / "resources" / "profiles", DEFAULT_COLOR_CATALOG)
        assert colors == [
            ("Bambu Lab", "Arctic Whisper", "#9CDBD9", "PLA Basic", "9cdbd9,ffffff", "gradient"),
            ("Bambu Lab", "Gilded Rose", "#FF9425", "PLA Silk", "ff9425,c16784", "dual-color"),
            ("Bambu Lab", "Tri Test", "#111111", "PLA Silk", "111111,222222,333333", "tri-color"),
            ("Bambu Lab", "Mandarin Orange", "#FFA06A", "TPU 75A(2.85mm)", None, None),
        ]
        assert skipped == ["PLA Basic Blue Gray: #5B6579 is 'Blue Grey' already", "PC Transparent: transparent"]

    def test_the_product_line_is_spelled_like_the_preset(self):
        assert gen.product_line("TPU 75A (2.85mm)") == "TPU 75A(2.85mm)"
        assert gen.product_line("PLA  Basic") == "PLA Basic"

    def test_a_studio_copy_inside_another_repo_does_not_take_its_ref(self, studio):
        assert gen.studio_source(studio) == {"version": "02.09.00.89", "ref": "(not a git checkout)"}

    def test_the_output_names_its_source(self, studio):
        text = gen.render([("Bambu Lab", "X", "#000001", "PLA Basic", None, None)], gen.studio_source(studio))
        assert "scripts/generate_studio_colors.py" in text
        assert "profile version 02.09.00.89" in text


class TestTheCommittedList:
    def test_the_header_names_the_studio_profile_version(self):
        head = (REPO_ROOT / "backend/app/core/catalog_studio_colors.py").read_text(encoding="utf-8")[:400]
        assert "scripts/generate_studio_colors.py" in head
        assert re.search(r"profile version \d{2}\.\d{2}\.\d{2}\.\d{2}", head), head

    def test_no_studio_colour_repeats_a_hand_kept_one(self):
        hand = {color_key(m, mat, n) for m, n, _h, mat in DEFAULT_COLOR_CATALOG}
        hexes = {color_key(m, mat, h) for m, _n, h, mat in DEFAULT_COLOR_CATALOG}
        for manufacturer, name, hex_color, material, extra, _effect in STUDIO_COLOR_CATALOG:
            assert color_key(manufacturer, material, name) not in hand, name
            if not extra:
                assert color_key(manufacturer, material, hex_color) not in hexes, name

    def test_studio_colours_are_valid_rows(self):
        for _m, name, hex_color, _mat, extra, effect in STUDIO_COLOR_CATALOG:
            assert re.fullmatch(r"#[0-9A-F]{6}", hex_color), name
            assert (extra is None) == (effect is None), name
            if extra:
                assert re.fullmatch(r"[0-9a-f]{6}(,[0-9a-f]{6})+", extra), name
                assert effect in EFFECT_TYPES, name

    def test_the_tpu_75a_colours_use_the_presets_spelling(self):
        materials = {c[3] for c in STUDIO_COLOR_CATALOG if c[3].startswith("TPU 75A")}
        assert materials == {"TPU 75A(2.85mm)"}

    def test_the_silk_plus_colours_are_filed_under_their_own_line(self):
        silk_plus = {(n, h) for m, n, h, mat in DEFAULT_COLOR_CATALOG if m == "Bambu Lab" and mat == "PLA Silk+"}
        assert silk_plus == set(m302.SILK_PLUS)
        assert not [c for c in DEFAULT_COLOR_CATALOG if c[0] == "Bambu Lab" and c[3] == "PLA Silk"]

    def test_no_two_defaults_are_the_same_colour(self):
        keys = [_key(c) for c in default_colors()]
        assert len(keys) == len(set(keys))


# ── m302 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_new_install_holds_every_default(factory):
    await m001._seed_color_catalog(factory)
    await m302.seed(factory)

    rows = await _rows(factory)
    assert set(rows) == {_key(c) for c in default_colors()}
    gradient = next(c for c in default_colors() if c.extra_colors)
    row = rows[_key(gradient)]
    assert (row.extra_colors, row.effect_type, row.is_default) == (gradient.extra_colors, gradient.effect_type, True)


@pytest.mark.asyncio
async def test_the_seeded_silk_plus_colours_move_and_an_edited_one_stays(factory):
    async with factory() as db:
        db.add_all(
            [
                ColorCatalogEntry(
                    manufacturer="Bambu Lab",
                    color_name="Gold",
                    hex_color="#f4a925",
                    material="PLA Silk",
                    is_default=True,
                ),
                # A person changed the hex: no longer the seeded row.
                ColorCatalogEntry(
                    manufacturer="Bambu Lab",
                    color_name="Mint",
                    hex_color="#96DCBA",
                    material="PLA Silk",
                    is_default=True,
                ),
                # Another brand's silk is not Bambu's.
                ColorCatalogEntry(manufacturer="eSUN", color_name="Gold", hex_color="#F4A925", material="PLA Silk"),
            ]
        )
        await db.commit()

    await m302.seed(factory)

    async with factory() as db:
        rows = (
            await db.execute(select(ColorCatalogEntry).where(ColorCatalogEntry.color_name.in_(["Gold", "Mint"])))
        ).scalars()
        found = {(r.manufacturer, r.color_name, r.hex_color, r.material) for r in rows}
    assert ("Bambu Lab", "Gold", "#f4a925", "PLA Silk+") in found
    assert ("Bambu Lab", "Mint", "#96DCBA", "PLA Silk") in found
    assert ("eSUN", "Gold", "#F4A925", "PLA Silk") in found
    # Studio's own PLA Silk Gold arrives beside them.
    assert ("Bambu Lab", "Gold", "#E5B03D", "PLA Silk") in found


@pytest.mark.asyncio
async def test_a_colour_the_catalogue_holds_is_not_added_again(factory):
    """Studio spells the line "TPU 75A (2.85mm)" in its colour file; a row added by hand that way is the default."""
    async with factory() as db:
        db.add(
            ColorCatalogEntry(
                manufacturer="Bambu Lab", color_name="Black", hex_color="#111111", material="TPU 75A (2.85mm)"
            )
        )
        await db.commit()

    await m302.seed(factory)

    async with factory() as db:
        tpu = (
            (await db.execute(select(ColorCatalogEntry).where(ColorCatalogEntry.material.like("TPU 75A%"))))
            .scalars()
            .all()
        )
    black = [r for r in tpu if r.color_name == "Black"]
    assert [(r.material, r.hex_color) for r in black] == [("TPU 75A (2.85mm)", "#111111")]
    assert {r.material for r in tpu if r.color_name != "Black"} == {"TPU 75A(2.85mm)"}


@pytest.mark.asyncio
async def test_the_replay_adds_nothing_twice(factory):
    """The DEBUG replay of the latest migration runs the step again: nothing is doubled."""
    await m001._seed_color_catalog(factory)
    await m302.seed(factory)
    first = await _rows(factory)
    await m302.seed(factory)
    async with factory() as db:
        count = len((await db.execute(select(ColorCatalogEntry.id))).all())
    assert count == len(first) == len(default_colors())
    # Studio's PLA Silk White is #FFFFFF, as Silk+ White is: it stays in its own line.
    assert set(await _rows(factory)) == set(first)


@pytest.mark.asyncio
async def test_an_unnamed_rfid_spool_gets_its_colour_name(factory):
    await m001._seed_color_catalog(factory)
    async with factory() as db:
        db.add_all(
            [
                # Silk+ Gold, the line the AMS reported: "PLA" + "Silk+".
                Spool(material="PLA", subtype="Silk+", rgba="F4A925FF", brand="Bambu Lab", data_origin="rfid_auto"),
                # Studio's gradient: its stops and effect come with the name.
                Spool(material="PLA", subtype="Basic", rgba="E94B3CFF", brand="Bambu Lab", data_origin="rfid_auto"),
                # PLA Silk's #0047BB is Neon City and Midnight Blaze: undecided.
                Spool(material="PLA", subtype="Silk", rgba="0047BBFF", brand="Bambu Lab", data_origin="rfid_auto"),
                # A clear roll, a name a person set, a spool added by hand.
                Spool(material="PLA", subtype="Basic", rgba="FFFFFF00", brand="Bambu Lab", data_origin="rfid_auto"),
                Spool(
                    material="PLA",
                    subtype="Silk+",
                    rgba="F4A925FF",
                    brand="Bambu Lab",
                    data_origin="rfid_auto",
                    color_name="My Gold",
                ),
                Spool(material="PLA", subtype="Silk+", rgba="F4A925FF", brand="Bambu Lab", data_origin="manual"),
            ]
        )
        await db.commit()

    await m302.seed(factory)

    async with factory() as db:
        spools = (await db.execute(select(Spool).order_by(Spool.id))).scalars().all()
    assert [(s.color_name, s.extra_colors, s.effect_type) for s in spools] == [
        ("Gold", None, None),
        ("Solar Breeze", "e94b3c,ffffff", "gradient"),
        (None, None, None),
        (None, None, None),
        ("My Gold", None, None),
        (None, None, None),
    ]


# ── what reads the catalogue ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_hex_two_colours_of_the_line_share_gets_no_name(factory):
    await m001._seed_color_catalog(factory)
    await m302.seed(factory)
    async with factory() as db:
        assert await resolve_bambu_color(db, "0047BBFF", "PLA Silk") is None
        gilded = await resolve_bambu_color(db, "FF9425FF", "PLA Silk")
        assert (gilded.name, gilded.extra_colors, gilded.effect_type) == ("Gilded Rose", "ff9425,c16784", "dual-color")
        assert (await resolve_bambu_color(db, "F4A925FF", "PLA Silk+")).name == "Gold"
        assert (await resolve_bambu_color(db, "E5B03DFF", "PLA Silk")).name == "Gold"
        # Without a sub-brand the first row still decides, as before.
        assert (await resolve_bambu_color(db, "FFFFFFFF", None)).name == "Jade White"


@pytest.mark.asyncio
async def test_a_multi_colour_row_does_not_name_a_plain_hex(async_client, db_session):
    db_session.add_all(
        ColorCatalogEntry(**c._asdict(), is_default=True) for c in default_colors() if c.manufacturer == "Bambu Lab"
    )
    await db_session.commit()

    data = (await async_client.get("/api/v1/inventory/colors/map")).json()

    solar = next(c for c in default_colors() if c.color_name == "Solar Breeze")
    assert solar.hex_color.lstrip("#").lower() not in data["colors"]
    assert all(entry["name"] != "Solar Breeze" for entry in data["bambu"])
    assert data["colors"]["ffa06a"] == "Mandarin Orange"


@pytest.mark.asyncio
async def test_reset_restores_every_default(async_client, db_session):
    db_session.add(ColorCatalogEntry(manufacturer="Mine", color_name="Odd", hex_color="#010203", material="PLA"))
    await db_session.commit()

    response = await async_client.post("/api/v1/inventory/colors/reset")

    assert response.status_code == 200
    rows = (await db_session.execute(select(ColorCatalogEntry))).scalars().all()
    by_key = {color_key(r.manufacturer, r.material, r.color_name): r for r in rows}
    assert set(by_key) == {_key(c) for c in default_colors()}
    gradient = next(c for c in default_colors() if c.extra_colors)
    row = by_key[_key(gradient)]
    assert (row.extra_colors, row.effect_type) == (gradient.extra_colors, gradient.effect_type)


@pytest.mark.asyncio
async def test_configure_slot_lists_the_silk_plus_palette_for_silk_plus(async_client, db_session):
    """The family palette is the exact line: PLA Silk+ shows its colours, PLA Silk its own."""
    await async_client.post("/api/v1/inventory/colors/reset")

    silk_plus = (
        await async_client.get("/api/v1/inventory/colors/family", params={"filament_family_id": "GFA06"})
    ).json()
    silk = (await async_client.get("/api/v1/inventory/colors/family", params={"filament_family_id": "GFA05"})).json()

    assert {(c["color_name"], c["hex_color"]) for c in silk_plus} == set(m302.SILK_PLUS)
    assert ("Gold", "#E5B03D") in {(c["color_name"], c["hex_color"]) for c in silk}
    assert ("Gold", "#F4A925") not in {(c["color_name"], c["hex_color"]) for c in silk}
