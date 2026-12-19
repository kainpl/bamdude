"""The spare-parts stock has one writer (``services/spare_parts_stock.py``).

Batches, instances, installations, acts and their lines are built there and nowhere else, and
nothing else writes what moves the stock: a batch's remainder, an instance's state, an
installation's removal or the item's stock counters -- nor, since m318, an instance's counter seed
and serial, an accessory's place for its parts, where an act line's money went, or a part's price
waiting on a carrier. The routes, the record's page, a printer's deletion and the valuation writer
only call it.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "spare_parts_stock.py"
FIELDS = {
    "quantity_remaining",
    "state",
    "removed_at",
    "stock_new",
    "stock_used",
    "low_notified",
    # m318 (spec equipment-wear-depreciation): an instance's counter seed and serial, where a
    # part stands in an accessory, and where an act line's money went.
    "usage_seed",
    "usage_basis",
    "serial",
    "serial_reported",
    "price_to_carrier",
    "carrier_instance_id",
    "ams_unit",
    "reported_here",
    "value_amount",
    "value_state",
    "value_printer_id",
    "value_instance_id",
    "usage_at",
    # A part's price waiting on a carrier: made and settled here (the valuation writer asks).
    "resolved_at",
    "resolved_by_name",
}
BUILT = {
    "SparePartAct",
    "SparePartBatch",
    "SparePartInstance",
    "SparePartInstallation",
    "SparePartActLine",
    "PendingCarrierPrice",
}
#: A module writing ``state`` or ``removed_at`` of something else is no offence unless it knows the stock.
STOCK_NAMES = ("SparePart", "spare_part", "PendingCarrierPrice", "stock_new", "stock_used", "low_notified")


def _name(node) -> str | None:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def _offences(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    knows_stock = any(name in source for name in STOCK_NAMES)
    where = path.relative_to(APP)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name(node.func)
            if name in BUILT:
                found.append(f"{where}:{node.lineno} builds {name}")
            if name in ("update", "delete") and node.args and _name(node.args[0]) in BUILT | {"SparePartItem"}:
                found.append(f"{where}:{node.lineno} {name}s {_name(node.args[0])}")
        if not knows_stock:
            continue
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(part, ast.Attribute) and part.attr in FIELDS:
                    found.append(f"{where}:{node.lineno} assigns .{part.attr}")
    return found


def test_the_writer_exists():
    assert WRITER.is_file()


def test_the_guard_sees_a_second_writer(tmp_path):
    door = tmp_path / "door.py"
    door.write_text(
        "from backend.app.models.spare_parts_stock import SparePartAct, SparePartBatch\n"
        "async def take(db, batch, item, instance):\n"
        "    batch.quantity_remaining -= 1\n"
        "    item.stock_new, instance.state = 0, 'retired'\n"
        "    db.add(SparePartAct(kind='loss'))\n"
        "    await db.execute(update(SparePartBatch).values(quantity_remaining=0))\n"
        "    await db.execute(delete(SparePartAct))\n",
        encoding="utf-8",
    )
    global APP
    saved, APP = APP, tmp_path
    try:
        assert len(_offences(door)) == 6
    finally:
        APP = saved


def test_nothing_else_writes_the_stock():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences.extend(_offences(path))
    assert offences == []
