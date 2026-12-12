"""A printer's print and filament counters have one writer (``services/printer_counters.py``, N47).

``Printer.print_count`` / ``Printer.filament_grams_total`` and the archive's ``printer_counted`` mark
and ``printer_counted_grams`` are written only there: ``count_finished_print`` once per print,
``follow_weight`` when a counted print's weight changes, ``pass_over_print`` for a stop nobody
measured, ``restored_history`` for a print a restore brings back. The mark makes a second end of the
same print count nothing. A door that wrote a counter
itself would count a print twice or not at all, and one that set or reset the mark alone would leave
a print out of the counters for good, or count it again.

The guard knows the write shapes in ``SHAPES``, whatever the variable is called: an assignment (an
attribute or a key), ``setattr``, a keyword (``.values(f=…)``, ``set_=dict(f=…)``, a constructor), a
column written in a key's place (a dict keyed by ``Model.f``, an ``ordered_values`` pair,
``dict.fromkeys`` / ``dict(zip(…))`` / a comprehension over a list of columns, ``from_select``'s
names), and any string or ``.key`` / ``.name`` that names a field -- a dict's key wherever the dict is
built, SQL text however it is put together, a name held for ``setattr``. A docstring is no write. It is
a guard, not a proof: what never spells a field (a copy of every column, as the portable restore makes)
and a column list held in a name are outside it. A read that has to spell a field by name (a log line,
a response dict, ``getattr``) is listed in ``READS`` by its function, with why; a listed function is
trusted with the field's name -- a string-shaped write there passes too -- so a listing is reviewed as
a write would be. A route that sets whatever its body carries is covered by its schema: no create or
update schema carries them. ``print_count`` is also a library file's own count (``LibraryFile.print_count``, its
reprints): only its own writers, by name, may write that name.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "printer_counters.py"
FIELDS = {"print_count", "filament_grams_total", "printer_counted", "printer_counted_grams"}
# The library file's count, by the functions that write it: its reprints, and a list's response row.
LIBRARY_COUNT = "print_count"
LIBRARY_WRITERS = {
    ("main.py", "_bump_library_file_usage"),
    ("services/library_usage.py", "_increment_locked"),
    ("api/routes/library.py", "list_files"),
}
# Functions that read a counter by its name -- a string or ``.key`` -- and write none: (file, function) -> why.
READS: dict[tuple[str, str], str] = {}
# How a read spells a field; a listed read may.
NAMING = {"names in a string", "names by .key", "names by .name"}
# Calls whose dict arguments are written.
STATEMENT_CALLS = {
    "values",
    "execute",
    "executemany",
    "exec_driver_sql",
    "update",
    "insert",
    "bulk_update_mappings",
    "bulk_insert_mappings",
}
SQL_CALLS = {"text", "execute", "exec_driver_sql", "executemany"}
SQL_WRITE = re.compile(r"^\s*(update|insert|replace)\b", re.IGNORECASE)
# A field named in any string: a dict key, SQL text, a name held for setattr.
FIELD_WORD = re.compile(r"\b(" + "|".join(sorted(FIELDS, key=len, reverse=True)) + r")\b")
SCHEMAS = APP / "schemas"
# The two ends of a print that hand it to the writer.
CALLERS = {
    APP / "main.py": "printer_counters.count_finished_print(",
    APP / "services" / "print_reconciliation.py": "printer_counters.count_finished_print(",
}


def _column_field(node: ast.AST | None) -> str | None:
    """The field a column expression names: ``Model.f`` / ``table.c.f``, or its ``.key`` / ``.name``."""
    if not isinstance(node, ast.Attribute):
        return None
    if node.attr in FIELDS:
        return node.attr
    if node.attr in {"key", "name"} and isinstance(node.value, ast.Attribute) and node.value.attr in FIELDS:
        return node.value.attr
    return None


def _key_name(key: ast.AST | None) -> str | None:
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return _column_field(key)


def _columns(node: ast.AST | None) -> set[str]:
    """The fields a list, tuple or set of columns names."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return {field for field in map(_column_field, node.elts) if field in FIELDS}
    return set()


def _dict_fields(node: ast.AST) -> set[str]:
    """The field names a dict literal (or a list or tuple of them) keys."""
    if isinstance(node, ast.Dict):
        return {name for name in map(_key_name, node.keys) if name in FIELDS}
    if isinstance(node, (ast.List, ast.Tuple)):
        return set().union(*(_dict_fields(element) for element in node.elts))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        return {keyword.arg for keyword in node.keywords if keyword.arg in FIELDS}
    return set()


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _writes(tree: ast.AST) -> list[tuple[int, str, str]]:
    """Every write of a counter field in ``tree``: (line, field, how)."""
    found: list[tuple[int, str, str]] = []
    # A bare string statement is a docstring (or a comment): it writes nothing.
    docstrings = {
        id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            found += [
                (node.lineno, field, "names in a string") for field in sorted(set(FIELD_WORD.findall(node.value)))
            ]
        if isinstance(node, ast.Attribute) and node.attr in {"key", "name"} and _column_field(node):
            found.append((node.lineno, _column_field(node), f"names by .{node.attr}"))
        if isinstance(node, ast.Dict):
            found += [(node.lineno, field, "keys a dict") for field in map(_column_field, node.keys) if field in FIELDS]
        if isinstance(node, ast.DictComp):
            for generator in node.generators:
                found += [(node.lineno, field, "keys a dict") for field in sorted(_columns(generator.iter))]
        targets: list[ast.AST] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(part, ast.Attribute) and part.attr in FIELDS:
                    found.append((node.lineno, part.attr, "assigns"))
                if isinstance(part, ast.Subscript) and _key_name(part.slice) in FIELDS:
                    found.append((node.lineno, _key_name(part.slice), "assigns a key"))
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name == "setattr" and len(node.args) >= 2 and _key_name(node.args[1]) in FIELDS:
            found.append((node.lineno, _key_name(node.args[1]), "setattr"))
        for keyword in node.keywords:
            if keyword.arg in FIELDS:
                found.append((node.lineno, keyword.arg, "passes"))
            elif keyword.arg is None and name in STATEMENT_CALLS:
                found += [(node.lineno, field, "passes **") for field in _dict_fields(keyword.value)]
        if name in STATEMENT_CALLS:
            for arg in node.args:
                found += [(node.lineno, field, "hands a dict") for field in _dict_fields(arg)]
        # A column in a key's place: an ordered pair, a dict made from a list of columns, from_select's names.
        if name == "ordered_values":
            for pair in node.args:
                if isinstance(pair, ast.Tuple) and pair.elts and _column_field(pair.elts[0]):
                    found.append((node.lineno, _column_field(pair.elts[0]), "orders values"))
        if name == "fromkeys" and node.args:
            found += [(node.lineno, field, "keys a dict") for field in sorted(_columns(node.args[0]))]
        if name == "dict" and node.args and isinstance(node.args[0], ast.Call) and _call_name(node.args[0]) == "zip":
            zipped = node.args[0].args
            found += [(node.lineno, field, "keys a dict") for field in sorted(_columns(zipped[0] if zipped else None))]
        if name == "from_select" and node.args:
            found += [(node.lineno, field, "inserts") for field in sorted(_columns(node.args[0]))]
        if name in SQL_CALLS:
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and SQL_WRITE.match(arg.value):
                    found += [(node.lineno, field, "SQL") for field in FIELDS if field in arg.value.lower()]
    return found


def _offences(path: Path, root: Path = APP, reads: dict[tuple[str, str], str] = READS) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    where = path.relative_to(root).as_posix()
    library_lines: set[int] = set()
    read_lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (where, node.name) in LIBRARY_WRITERS:
            library_lines |= {line for line, field, _ in _writes(node) if field == LIBRARY_COUNT}
        if (where, node.name) in reads:
            read_lines |= {line for line, _, how in _writes(node) if how in NAMING}
    return [
        f"{where}:{line} {how} {field}"
        for line, field, how in _writes(tree)
        if not (field == LIBRARY_COUNT and line in library_lines) and not (how in NAMING and line in read_lines)
    ]


def test_the_writer_exists():
    assert WRITER.is_file()


def test_nothing_else_writes_the_counters_or_the_mark():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences += _offences(path)
    assert offences == []


def test_the_writer_writes_the_mark_and_the_counters():
    passed = {line.rsplit(" ", 1)[-1] for line in _offences(WRITER) if " passes " in line}
    assert passed == FIELDS


def test_no_create_or_update_schema_carries_them():
    """A route that sets every field its body carries (``setattr(archive, field, value)``) cannot write them."""
    carried = []
    for path in SCHEMAS.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef) or not any(word in node.name for word in ("Create", "Update")):
                continue
            for item in node.body:
                if not (isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)):
                    continue
                field = item.target.id
                if field in FIELDS and (field != LIBRARY_COUNT or path.name != "library.py"):
                    carried.append(f"{path.name}:{node.name}.{field}")
    assert carried == []


SHAPES = {
    "p.print_count = 0": "assigns",
    "row.filament_grams_total += 1": "assigns",
    "setattr(p, 'printer_counted', False)": "setattr",
    "stmt.values(print_count=0)": "passes",
    "update(Printer).values({'filament_grams_total': 0})": "hands a dict",
    "update(Printer).values({Printer.print_count: 0})": "hands a dict",
    "update(Printer).values(**{'print_count': 0})": "passes **",
    "db.execute(stmt, [{'print_count': 0}, {'print_count': 1}])": "hands a dict",
    "db.execute(text('UPDATE printers SET print_count = 0'))": "SQL",
    "update(PrintArchive).values({'printer_counted': False})": "hands a dict",
    "row['printer_counted_grams'] = 0": "assigns a key",
    # Review r2's probe: shapes the r1 guard still missed.
    "insert(Printer).on_conflict_do_update(index_elements=['id'], set_={'print_count': 0})": "names in a string",
    "db.execute(update(Printer), params={'filament_grams_total': 0.0})": "names in a string",
    "vals = {'print_count': 0}\nupdate(Printer).values(vals)": "names in a string",
    "vals = {Printer.print_count: 0}\nupdate(Printer).values(vals)": "keys a dict",
    "db.execute(update(PrintArchive), [{'id': i, 'printer_counted': False} for i in ids])": "names in a string",
    "db.execute(text(f'UPDATE printers SET print_count = {n}'))": "names in a string",
    "sql = 'UPDATE printers SET print_count = 0'\ndb.execute(text(sql))": "names in a string",
    "db.execute(text('-- reset\\nUPDATE printers SET print_count = 0'))": "names in a string",
    "db.execute(text('UPDATE printers SET ' + 'print_count = 0'))": "names in a string",
    "name = 'print_count'\nsetattr(p, name, 0)": "names in a string",
    "stmt.values(set_=dict(printer_counted_grams=0))": "passes",
    # Review r3's probe: a column in a key's place, or a field spelled through its column.
    "setattr(p, Printer.print_count.key, 0)": "names by .key",
    "update(Printer).values({Printer.print_count.key: 0})": "keys a dict",
    "update(Printer).values({Printer.__table__.c.filament_grams_total.name: 0.0})": "names by .name",
    "update(Printer).ordered_values((Printer.print_count, 0), (Printer.filament_grams_total, 0.0))": "orders values",
    "update(Printer).values(dict.fromkeys([Printer.print_count, Printer.filament_grams_total], 0))": "keys a dict",
    "update(Printer).values({c: 0 for c in (Printer.print_count, Printer.filament_grams_total)})": "keys a dict",
    "update(PrintArchive).values(dict(zip([PrintArchive.printer_counted], [False])))": "keys a dict",
    "insert(Printer).from_select([Printer.name, Printer.print_count], select(Printer.name, literal(0)))": "inserts",
}


def test_the_guard_sees_every_write_shape(tmp_path):
    """Each shape the review r1 and r2 probes found the guard missing is an offence now."""
    (tmp_path / "services").mkdir()
    probe = tmp_path / "services" / "probe.py"
    for source, how in SHAPES.items():
        probe.write_text(source + "\n", encoding="utf-8")
        found = _offences(probe, tmp_path)
        assert any(f" {how} " in line for line in found), (source, found)
    # A library file's own count, written by its writer, is not the printer's.
    library = tmp_path / "services" / "library_usage.py"
    library.write_text(
        "async def _increment_locked(f, p):\n    stmt.values(print_count=LibraryFile.print_count + 1)\n",
        encoding="utf-8",
    )
    assert _offences(library, tmp_path) == []
    # A docstring that names a field writes nothing.
    prose = tmp_path / "services" / "prose.py"
    prose.write_text('"""Reads print_count."""\n\n\ndef f():\n    """The printer_counted mark."""\n', encoding="utf-8")
    assert _offences(prose, tmp_path) == []


READ_SHAPES = [
    "logger.info('printer %s print_count=%s', p.id, p.print_count)",
    "return {'print_count': p.print_count, 'grams': p.filament_grams_total}",
    "value = getattr(p, 'filament_grams_total')",
    "SORTS = {'print_count': Printer.print_count}",
]


@pytest.mark.parametrize("source", READ_SHAPES)
def test_a_read_that_spells_a_field_is_named_by_its_function(tmp_path, source):
    """Review r3: a read that names a counter by its string is an offence until ``READS`` lists its
    function -- and only what spells the name is excused there, never a write."""
    (tmp_path / "services").mkdir()
    probe = tmp_path / "services" / "report.py"
    probe.write_text(f"def row(p):\n    {source}\n    p.print_count = 0\n", encoding="utf-8")
    assert any(" names in a string " in line for line in _offences(probe, tmp_path, reads={}))
    listed = _offences(probe, tmp_path, reads={("services/report.py", "row"): "a report row"})
    assert listed == ["services/report.py:3 assigns print_count"]


def test_plain_reads_are_no_offence(tmp_path):
    (tmp_path / "services").mkdir()
    probe = tmp_path / "services" / "report.py"
    probe.write_text(
        "rows = db.execute(select(Printer.print_count, Printer.filament_grams_total))\n"
        "stmt = select(Printer).order_by(Printer.print_count.desc())\n"
        "due = (printer.print_count or 0) - last\n"
        "stmt = update(Reset).values(prints_at=printer.print_count)\n",
        encoding="utf-8",
    )
    assert _offences(probe, tmp_path, reads={}) == []


def test_every_listed_read_is_a_function_that_exists():
    for (file, function), why in READS.items():
        tree = ast.parse((APP / file).read_text(encoding="utf-8"))
        names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert function in names and why, (file, function)


def test_both_ends_of_a_print_hand_it_to_the_writer():
    for path, call in CALLERS.items():
        assert call in path.read_text(encoding="utf-8"), f"{path.relative_to(APP)} no longer counts the print"
