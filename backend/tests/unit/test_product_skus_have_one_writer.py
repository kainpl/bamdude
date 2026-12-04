"""Only services/product_skus.py writes a product's SKUs (spec workshop-variant-skus, rule 7).

A product's SKUs are its ``product_skus`` rows and their ``product_sku_options``. The
writer checks what no table constraint can — one option per group, options of this
product, no two equally specific SKUs (rule 6) — and takes the product's gate first;
a second writer would skip all of it. The scan sees, outside the writer and the models:

* building a ``ProductSku`` / ``ProductSkuOption``;
* Core ``insert`` / ``update`` / ``delete`` of either model, its ``__table__`` or the table
  by name — as the argument or as the table's own method; raw SQL naming the tables;
* the collections: assigning, deleting or augmenting ``.skus``, a list mutator on it,
  ``setattr(x, "skus", …)``, ``Product(skus=…)``;
* a SKU's own fields: assigning ``.sku_key`` / ``.set_key``;
* a SKU object: in a function that looks the entity up (``select(ProductSku)``,
  ``get(ProductSku, …)``), handing anything to ``delete`` / ``merge`` / ``add``.

Out of reach (named so nobody mistakes the guard for a proof): a SKU object reached
through another function or an attribute, a table name or SQL built at run time. A
product's deletion drops its SKUs through the ORM cascade of ``Product.skus`` — the
product's end, not a SKU write. Migrations are excluded (m282 moved the old column).
"""

import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
ALLOWED = {APP / "services" / "product_skus.py", APP / "models" / "product.py"}
MODELS = {"ProductSku", "ProductSkuOption"}
TABLES = {"product_skus", "product_sku_options"}
COLLECTION = "skus"
FIELDS = {"sku_key", "set_key"}
_STATEMENTS = {"insert", "update", "delete"}
_MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear"}
_SESSION_WRITES = {"add", "add_all", "delete", "merge"}
_RAW_WRITE = re.compile(r"\b(insert\s+into|delete\s+from|update)\s+product_skus?(_options)?\b", re.IGNORECASE)


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _names_a_table(node: ast.AST) -> bool:
    """``ProductSku``, ``ProductSku.__table__``, ``table("product_skus", …)``, ``tables["product_skus"]``."""
    if isinstance(node, ast.Name) and node.id in MODELS:
        return True
    if isinstance(node, ast.Attribute) and node.attr == "__table__":
        return _names_a_table(node.value)
    if isinstance(node, ast.Call) and _name(node.func) == "table" and node.args:
        first = node.args[0]
        return isinstance(first, ast.Constant) and first.value in TABLES
    if isinstance(node, ast.Subscript):
        key = node.slice
        return isinstance(key, ast.Constant) and key.value in TABLES
    return False


def _looks_up_the_entity(scope: ast.AST) -> bool:
    for node in ast.walk(scope):
        if isinstance(node, ast.Call) and _name(node.func) in {"select", "get", "get_one", "query"}:
            if node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in MODELS:
                return True
    return False


def _call_writes(node: ast.Call, lookups: bool) -> bool:
    func = node.func
    called = _name(func)
    if isinstance(func, ast.Name) and func.id in MODELS:
        return True
    if called in _STATEMENTS:
        if node.args and _names_a_table(node.args[0]):
            return True
        if isinstance(func, ast.Attribute) and _names_a_table(func.value):
            return True
    if called == "text" and node.args and isinstance(node.args[0], ast.Constant):
        if isinstance(node.args[0].value, str) and _RAW_WRITE.search(node.args[0].value):
            return True
    if isinstance(func, ast.Attribute) and called in _MUTATORS and _name(func.value) == COLLECTION:
        return True
    if called == "setattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
        if node.args[1].value == COLLECTION or node.args[1].value in FIELDS:
            return True
    if called == "Product" and any(k.arg == COLLECTION for k in node.keywords):
        return True
    return lookups and isinstance(func, ast.Attribute) and called in _SESSION_WRITES


def _target_writes(target: ast.AST) -> bool:
    if isinstance(target, ast.Attribute) and (target.attr == COLLECTION or target.attr in FIELDS):
        return True
    if isinstance(target, ast.Subscript):
        return _name(target.value) == COLLECTION
    if isinstance(target, ast.Tuple | ast.List):
        return any(_target_writes(t) for t in target.elts)
    return False


def _writes(tree: ast.AST) -> list[int]:
    lines: set[int] = set()
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    scopes = [(f, _looks_up_the_entity(f)) for f in functions] or []
    scopes.append((tree, False))
    for scope, lookups in scopes:
        for node in ast.walk(scope):
            if isinstance(node, ast.Call) and _call_writes(node, lookups):
                lines.add(node.lineno)
            elif isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign | ast.Delete):
                targets = node.targets if isinstance(node, ast.Assign | ast.Delete) else [node.target]
                if any(_target_writes(t) for t in targets):
                    lines.add(node.lineno)
    return sorted(lines)


def test_nothing_but_the_sku_writer_writes_skus():
    offenders = []
    for path in APP.rglob("*.py"):
        if path in ALLOWED or "migrations" in path.parts:
            continue
        for line in _writes(ast.parse(path.read_text(encoding="utf-8"))):
            offenders.append(f"{path.relative_to(APP)}:{line}")
    assert offenders == []


_WRITERS = [
    "db.add(ProductSku(product_id=1, sku='X', sku_key='x', set_key=''))",
    "row.options.append(ProductSkuOption(option_id=1, group_id=2))",
    "await db.execute(delete(ProductSku).where(ProductSku.product_id == 1))",
    "await db.execute(insert(ProductSkuOption.__table__), rows)",
    "await db.execute(ProductSku.__table__.update().values(sku='Y'))",
    "await db.execute(insert(table('product_skus', column('sku'))), rows)",
    "await db.execute(Base.metadata.tables['product_sku_options'].delete())",
    "await db.execute(text('DELETE FROM product_skus WHERE id = 1'))",
    "await db.execute(text('update product_sku_options set group_id = 2'))",
    "product.skus = []",
    "product.skus.clear()",
    "product.skus[:] = []",
    "setattr(product, 'skus', [])",
    "Product(name='x', skus=rows)",
    "row.sku_key = 'x'",
    "row.set_key = '1,2'",
    "async def drop(db):\n    row = await db.get(ProductSku, 1)\n    await db.delete(row)",
    "async def drop(db):\n    rows = (await db.scalars(select(ProductSku))).all()\n    for row in rows:\n        await db.delete(row)",
]


def test_the_scan_sees_a_writer_when_there_is_one():
    missed = [snippet for snippet in _WRITERS if not _writes(ast.parse(snippet))]
    assert missed == []


def test_reads_are_not_writes():
    reads = [
        "rows = (await db.execute(select(ProductSku).where(ProductSku.product_id == 1))).scalars().all()",
        "line.sku = product.sku",
        "query = query.where(ProductSku.sku.ilike(needle))",
        "async def drop(db, line):\n    await db.delete(line)",
        "skus = await product_skus.load(db, ids)",
        "out = {'sku': product.sku, 'skus': skus}",
        "return ProductResponse(id=1, skus=await _skus_out(db, 1, groups))",
    ]
    assert [snippet for snippet in reads if _writes(ast.parse(snippet))] == []
