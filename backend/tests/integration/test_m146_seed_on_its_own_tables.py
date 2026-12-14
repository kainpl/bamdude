"""m146's seed writes only m146's columns, and the rows it writes are the ones the models wrote.

The PostgreSQL import of a SQLite file below m146 resumes the chain without
``create_all``: m146 builds ``label_templates`` from its own DDL and its seed
runs next. A seed that inserts through the live model names every column a
later migration added (m306's ``subject``) and stops the import. A fresh
install runs the same seed on ``create_all`` tables, where the model's
Python-side defaults have no server default behind them.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.migrations import m146_label_templates as m146

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

_GROUPS_DDL = (
    "CREATE TABLE groups (id INTEGER PRIMARY KEY, name VARCHAR(100), description VARCHAR(500),"
    " permissions JSON, is_system BOOLEAN, created_at DATETIME, updated_at DATETIME)"
)


async def _groups(conn) -> None:
    await conn.exec_driver_sql(_GROUPS_DDL)
    await conn.exec_driver_sql(
        "INSERT INTO groups (id, name, permissions, is_system) VALUES"
        " (1, 'Administrators', '[]', 1), (2, 'Operators', '[]', 1), (3, 'Viewers', '[]', 1),"
        " (4, 'Custom', '[]', 0)"
    )


def _rows(result) -> list[tuple]:
    return sorted(tuple(row) for row in result.all())


_TEMPLATE_COLUMNS = "name, description, width_mm, height_mm, shape, target, elements, builtin_key, created_by"
_SHEET_COLUMNS = (
    "name, builtin_key, page_size, cell_width_mm, cell_height_mm, cols, rows,"
    " margin_top_mm, margin_left_mm, gap_x_mm, gap_y_mm"
)


async def _snapshot(conn) -> tuple[list[tuple], list[tuple]]:
    templates = _rows(await conn.exec_driver_sql(f"SELECT {_TEMPLATE_COLUMNS} FROM label_templates"))
    sheets = _rows(await conn.exec_driver_sql(f"SELECT {_SHEET_COLUMNS} FROM label_sheets"))
    return templates, sheets


class TestOnTheTablesItBuilt:
    async def test_upgrade_then_seed_without_create_all(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await _groups(conn)
                await m146.upgrade(conn)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            await m146.seed(sessions)
            await m146.seed(sessions)

            from backend.app.services.label_seed import BUILTIN_SHEETS, BUILTIN_TEMPLATES, STARTER_TEMPLATES

            async with engine.connect() as conn:
                templates, sheets = await _snapshot(conn)
                assert len(templates) == len(BUILTIN_TEMPLATES) + len(STARTER_TEMPLATES)
                assert len(sheets) == len(BUILTIN_SHEETS)
                permissions = {
                    name: json.loads(value)
                    for name, value in (await conn.execute(text("SELECT name, permissions FROM groups"))).all()
                }
                stamped = (await conn.execute(text("SELECT name FROM groups WHERE updated_at IS NOT NULL"))).all()
            assert "label_templates:write" in permissions["Administrators"]
            assert "label_templates:write" in permissions["Operators"]
            assert "label_templates:read" in permissions["Viewers"]
            assert "label_templates:write" not in permissions["Viewers"]
            assert permissions["Custom"] == []
            assert sorted(name for (name,) in stamped) == ["Administrators", "Operators", "Viewers"]
        finally:
            await engine.dispose()


class TestOnAFreshInstall:
    async def test_the_rows_are_the_ones_the_models_wrote(self):
        """The same rows as the seed's earlier ORM inserts, on ``create_all`` tables."""
        from backend.app.core.database import Base, import_all_models
        from backend.app.models.label_template import LabelSheet, LabelTemplate
        from backend.app.services.label_seed import BUILTIN_SHEETS, BUILTIN_TEMPLATES, STARTER_TEMPLATES

        import_all_models()
        snapshots = []
        for through_the_models in (False, True):
            engine = create_async_engine("sqlite+aiosqlite:///:memory:")
            try:
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                if through_the_models:
                    async with sessions() as db:
                        for row in (*BUILTIN_TEMPLATES, *STARTER_TEMPLATES):
                            db.add(LabelTemplate(**row))
                        for row in BUILTIN_SHEETS:
                            db.add(LabelSheet(**row))
                        await db.commit()
                else:
                    await m146.seed(sessions)
                async with engine.connect() as conn:
                    snapshots.append(await _snapshot(conn))
                    if not through_the_models:
                        subjects = {s for (s,) in (await conn.execute(select(LabelTemplate.subject))).all()}
                        assert subjects == {"spool"}
            finally:
                await engine.dispose()
        assert snapshots[0] == snapshots[1]


async def test_every_seeded_key_is_a_column_m146_has():
    """A key added to a seeded row later belongs to a later migration, not to m146's insert."""
    from backend.app.services.label_seed import BUILTIN_SHEETS, BUILTIN_TEMPLATES, STARTER_TEMPLATES

    template_columns = set(m146._templates.c.keys())
    sheet_columns = set(m146._sheets.c.keys())
    for row in (*BUILTIN_TEMPLATES, *STARTER_TEMPLATES):
        assert set(row) <= template_columns, set(row) - template_columns
    for row in BUILTIN_SHEETS:
        assert set(row) <= sheet_columns, set(row) - sheet_columns
