"""The one writer of a line's configuration (spec workshop-product-variants, rules 5, 11–14)."""

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.finished_stock import StockItem, StockItemPartCount
from backend.app.models.library import LibraryFile
from backend.app.models.line_config import ProjectLineChoice, ProjectLinePartCount
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.services import line_config, part_stock
from backend.tests.fixtures.part_bindings import bind
from backend.tests.fixtures.sliced_sources import slice_parts

pytestmark = pytest.mark.integration


async def _group(db, product, name, options, default_index=0):
    group = ProductVariantGroup(product_id=product.id, name=name, position=0)
    db.add(group)
    await db.flush()
    opts = [ProductVariantOption(group_id=group.id, name=o, position=i) for i, o in enumerate(options)]
    db.add_all(opts)
    await db.flush()
    group.default_option_id = opts[default_index].id
    await db.flush()
    return group, opts


@pytest.fixture
async def pipe(db_session):
    """«Pipe»: flask ×1; tail straight (standard) / angled; one order with a line of 4."""
    product = Product(name="Pipe")
    db_session.add(product)
    await db_session.flush()
    group, (straight, angled) = await _group(db_session, product, "Tail", ["straight", "angled"])
    parts = {
        name: bind(
            ProductPart(
                product_id=product.id,
                kind="printed",
                name=name,
                name_key=name,
                qty_per_unit=1,
                aliases=[name],
                sort_order=i,
            ),
            *options,
        )
        for i, (name, options) in enumerate((("flask", ()), ("straight", (straight,)), ("angled", (angled,))))
    }
    db_session.add_all(parts.values())
    await db_session.flush()
    # A variant product's line needs its kit sliced (spec product-part-variant-combinations, п. 10).
    await slice_parts(db_session, product.id, parts.values())
    project = Project(name="O")
    db_session.add(project)
    await db_session.flush()
    line = ProjectLine(project_id=project.id, product_id=product.id, quantity=4)
    db_session.add(line)
    await db_session.flush()
    await line_config.seed_line(db_session, line, choices=None, counts=None)
    await db_session.commit()
    return {"product": product, "group": group, "straight": straight, "angled": angled, "parts": parts, "line": line}


async def _choices(db, line_id):
    rows = (
        await db.execute(
            select(ProjectLineChoice.group_id, ProjectLineChoice.option_id).where(ProjectLineChoice.line_id == line_id)
        )
    ).all()
    return dict(rows)


async def _counts(db, line_id):
    rows = (
        await db.execute(
            select(ProjectLinePartCount.part_id, ProjectLinePartCount.qty).where(
                ProjectLinePartCount.line_id == line_id
            )
        )
    ).all()
    return dict(rows)


@pytest.mark.asyncio
async def test_a_new_line_gets_the_standard_option_written(db_session, pipe):
    line = pipe["line"]
    assert await _choices(db_session, line.id) == {pipe["group"].id: pipe["straight"].id}
    assert line.config_key == f"{pipe['group'].id}={pipe['straight'].id}"


@pytest.mark.asyncio
async def test_choosing_another_option_rewrites_choice_key_and_journal(db_session, pipe):
    line, gid = pipe["line"], pipe["group"].id
    await line_config.set_configuration(db_session, line, choices={gid: pipe["angled"].id}, counts={}, actor=None)
    await db_session.commit()
    assert await _choices(db_session, line.id) == {gid: pipe["angled"].id}
    assert line.config_key == f"{gid}={pipe['angled'].id}"
    events = (
        (await db_session.execute(select(ProjectEvent).where(ProjectEvent.kind == "line_configured"))).scalars().all()
    )
    assert len(events) == 1
    payload = events[0].payload
    assert payload["line_id"] == line.id and payload["product"] == "Pipe"
    assert payload["from"]["choices"] == [["Tail", "straight"]]
    assert payload["to"]["choices"] == [["Tail", "angled"]]


@pytest.mark.asyncio
async def test_a_count_equal_to_the_standard_is_not_stored(db_session, pipe):
    line, flask = pipe["line"], pipe["parts"]["flask"]
    await line_config.set_configuration(db_session, line, choices={}, counts={flask.id: 1}, actor=None)
    assert await _counts(db_session, line.id) == {}
    await line_config.set_configuration(db_session, line, choices={}, counts={flask.id: 2}, actor=None)
    assert await _counts(db_session, line.id) == {flask.id: 2}
    assert line.config_key.endswith(f"|{flask.id}=2")


@pytest.mark.asyncio
async def test_foreign_option_or_part_is_422(db_session, pipe):
    other = Product(name="Other")
    db_session.add(other)
    await db_session.flush()
    other_group, (other_option,) = await _group(db_session, other, "X", ["x"])
    other_part = ProductPart(product_id=other.id, kind="printed", name="o", name_key="o", qty_per_unit=1)
    db_session.add(other_part)
    await db_session.flush()
    line = pipe["line"]
    for kwargs in (
        {"choices": {other_group.id: other_option.id}, "counts": {}},
        {"choices": {pipe["group"].id: other_option.id}, "counts": {}},
        {"choices": {}, "counts": {other_part.id: 1}},
        {"choices": {}, "counts": {pipe["parts"]["flask"].id: 10000}},
    ):
        with pytest.raises(line_config.LineConfigError) as err:
            await line_config.set_configuration(db_session, line, actor=None, **kwargs)
        assert err.value.status == 422


@pytest.mark.asyncio
async def test_a_parts_line_needs_a_part(db_session, pipe):
    line = ProjectLine(project_id=pipe["line"].project_id, product_id=pipe["product"].id, quantity=1, mode="parts")
    db_session.add(line)
    await db_session.flush()
    with pytest.raises(line_config.LineConfigError) as err:
        await line_config.seed_line(db_session, line, choices=None, counts={pipe["parts"]["flask"].id: 0})
    assert err.value.status == 422
    await line_config.seed_line(db_session, line, choices=None, counts={pipe["parts"]["angled"].id: 3})
    assert await _choices(db_session, line.id) == {}
    assert line.config_key == f"parts:{pipe['parts']['angled'].id}=3"


@pytest.mark.asyncio
async def test_the_reservation_moves_to_the_new_configuration(db_session, pipe):
    line, parts = pipe["line"], pipe["parts"]
    for name, qty in (("flask", 5), ("straight", 5), ("angled", 2)):
        await part_stock.move(db_session, part_id=parts[name].id, delta=qty, reason="manual", note="counted")
    assert await part_stock.reserve_for_line(db_session, line, 4) == 4
    outcome = await line_config.set_configuration(
        db_session, line, choices={pipe["group"].id: pipe["angled"].id}, counts={}, actor=None
    )
    assert (outcome.reserved_before, outcome.reserved_after) == (4, 2)
    balances = await part_stock.balances(db_session, pipe["product"].id)
    assert balances[parts["straight"].id] == 5
    assert balances[parts["angled"].id] == 0
    assert balances[parts["flask"].id] == 3


@pytest.mark.asyncio
async def test_dry_run_reports_printed_and_queued_of_parts_that_drop(db_session, pipe):
    line = pipe["line"]
    file = LibraryFile(
        filename="t.gcode.3mf",
        file_path="t",
        file_size=1,
        file_type="gcode",
        file_metadata={"plates": [{"index": 1, "printable_objects": {"1": "straight"}, "print_time_seconds": 60}]},
    )
    db_session.add(file)
    await db_session.flush()
    db_session.add(ProductPlate(product_id=pipe["product"].id, library_file_id=file.id, plate_index=0))
    archive = PrintArchive(
        project_id=line.project_id,
        project_line_id=line.id,
        library_file_id=file.id,
        plate_index=1,
        filename="t",
        file_path="",
        file_size=0,
        status="completed",
        quantity=1,
    )
    db_session.add(archive)
    await db_session.flush()
    db_session.add(PrintArchivePart(archive_id=archive.id, name="straight", name_key="straight", quantity=3))
    queue = PrinterQueue(id=1, printer_id=1)
    db_session.add(queue)
    await db_session.flush()
    db_session.add(
        PrintQueueItem(
            queue_id=queue.id,
            project_id=line.project_id,
            project_line_id=line.id,
            library_file_id=file.id,
            plate_id=1,
            status="pending",
        )
    )
    await db_session.commit()
    before_key = line.config_key
    outcome = await line_config.set_configuration(
        db_session, line, choices={pipe["group"].id: pipe["angled"].id}, counts={}, actor=None, dry_run=True
    )
    dropped = {d.name: (d.per_before, d.per_after, d.printed, d.queued) for d in outcome.dropping}
    assert dropped == {"straight": (1, 0, 3, 1)}
    assert line.config_key == before_key
    assert await _choices(db_session, line.id) == {pipe["group"].id: pipe["straight"].id}
    assert (await db_session.execute(select(ProjectEvent))).scalars().all() == []


@pytest.mark.asyncio
async def test_a_new_group_is_written_into_existing_lines(db_session, pipe):
    group, (_black, white) = await _group(db_session, pipe["product"], "Colour", ["black", "white"], default_index=1)
    touched = await line_config.add_group_to_lines(db_session, group)
    assert touched == 1
    line = pipe["line"]
    assert (await _choices(db_session, line.id))[group.id] == white.id
    assert line.config_key == ";".join(
        f"{gid}={oid}" for gid, oid in sorted((await _choices(db_session, line.id)).items())
    )


@pytest.mark.asyncio
async def test_forget_part_and_line_remove_their_rows(db_session, pipe):
    line, flask = pipe["line"], pipe["parts"]["flask"]
    await line_config.set_configuration(db_session, line, choices={}, counts={flask.id: 2}, actor=None)
    await line_config.forget_part(db_session, flask.id)
    assert await _counts(db_session, line.id) == {}
    assert "|" not in line.config_key
    await line_config.forget_line(db_session, line.id)
    assert await _choices(db_session, line.id) == {}


async def _mount(db):
    """«Mount»: bushing ×4, ×8 in «1200»; spacer ×1 – a line and a stock position on «1200»."""
    product = Product(name="Mount")
    db.add(product)
    await db.flush()
    group, (w600, w1200) = await _group(db, product, "Size", ["600", "1200"])
    bushing = ProductPart(product_id=product.id, kind="printed", name="bushing", name_key="bushing", qty_per_unit=4)
    spacer = ProductPart(product_id=product.id, kind="printed", name="spacer", name_key="spacer", qty_per_unit=1)
    db.add_all([bind(bushing, w600, w1200, counts={w1200.id: 8}), bind(spacer)])
    project = Project(name="O")
    db.add(project)
    await db.flush()
    await slice_parts(db, product.id, [bushing, spacer])
    line = await _line(db, project, product, {group.id: w1200.id})
    await db.commit()
    return {"product": product, "group": group, "w1200": w1200, "bushing": bushing, "spacer": spacer, "line": line}


@pytest.mark.asyncio
@pytest.mark.parametrize(("changed", "merged"), [({"spacer": 3}, 11), ({"bushing": 5, "spacer": 3}, 8)])
async def test_a_merge_starts_from_the_lines_own_standard(db_session, changed, merged):
    """On a «1200» line the target's standard is its own 8: a line that changed only the
    source adds to 8, not to the general 4 – and a sum that IS 8 is no change at all."""
    mount = await _mount(db_session)
    line, bushing, spacer = mount["line"], mount["bushing"], mount["spacer"]
    counts = {mount[name].id: qty for name, qty in changed.items()}
    await line_config.set_configuration(db_session, line, choices={}, counts=counts, actor=None)
    line.composition_revisions = None  # a line saved before the documents
    await db_session.commit()
    await line_config.repoint_part(db_session, spacer.id, bushing.id)
    assert await _counts(db_session, line.id) == ({} if merged == 8 else {bushing.id: merged})


@pytest.mark.asyncio
async def test_a_part_offered_to_a_line_comes_with_the_lines_own_standard(db_session):
    mount = await _mount(db_session)
    offered = await line_config.candidates_for_line(db_session, mount["line"])
    assert {p.name: p.suggested_qty for p in offered.parts} == {"bushing": 8, "spacer": 1}


@pytest.mark.asyncio
async def test_an_unbound_option_freezes_its_own_count_on_a_line_without_a_document(db_session):
    mount = await _mount(db_session)
    line, bushing = mount["line"], mount["bushing"]
    line.composition_revisions = None
    await db_session.commit()
    w600 = next(link.option_id for link in bushing.option_links if link.option_id != mount["w1200"].id)
    assert await line_config.freeze_binding(db_session, bushing, {mount["group"].id: frozenset({w600})}, {}) == 1
    assert await _counts(db_session, line.id) == {bushing.id: 8}


async def _box(db, bound):
    """«Box»: body ×2 bound to the weights named in ``bound``; weight 400 (standard) / 600 /
    1200; one order with a saved line that chose 400 and one that chose 600.

    The lines are saved while body is still unbound (sliced, so every combination is
    open), and the binding comes afterwards: a line that chose a weight body does not
    name is a closed combination no door saves any more (spec
    product-part-variant-combinations, п. 10, 14) — it stands for one saved before."""
    product = Product(name="Box")
    db.add(product)
    await db.flush()
    group, options = await _group(db, product, "Weight", ["400", "600", "1200"])
    weight = dict(zip(("400", "600", "1200"), options, strict=True))
    body = bind(ProductPart(product_id=product.id, kind="printed", name="body", name_key="body", qty_per_unit=2))
    db.add(body)
    project = Project(name="O")
    db.add(project)
    await db.flush()
    await slice_parts(db, product.id, [body])
    lines = {}
    for w in ("400", "600"):
        lines[w] = await _line(db, project, product, {group.id: weight[w].id})
    bind(body, *(weight[w] for w in bound))
    await db.commit()
    return {"product": product, "project": project, "group": group, "weight": weight, "body": body, "lines": lines}


async def _line(db, project, product, choices):
    line = ProjectLine(project_id=project.id, product_id=product.id, quantity=1)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=choices, counts=None)
    return line


async def _position(db, box, choices, counts=None):
    key, choices, counts = await line_config.resolve(db, box["product"].id, choices, counts or {})
    item = StockItem(product_id=box["product"].id, config_key=key)
    db.add(item)
    await db.flush()
    await line_config.seed_item(db, item, choices, counts)
    return item


def _bound(box, *weights):
    return {box["group"].id: frozenset(box["weight"][w].id for w in weights)}


async def _configurations(db):
    """Every stored key and count of lines and stock positions."""
    statements = (
        select(StockItem.id, StockItem.config_key),
        select(StockItemPartCount.item_id, StockItemPartCount.part_id, StockItemPartCount.qty),
        select(ProjectLine.id, ProjectLine.config_key),
        select(ProjectLinePartCount.line_id, ProjectLinePartCount.part_id, ProjectLinePartCount.qty),
    )
    return [sorted((await db.execute(statement)).all()) for statement in statements]


@pytest.mark.asyncio
async def test_widening_a_binding_preserves_the_captured_kit(db_session):
    box = await _box(db_session, bound=("400",))
    body, lines = box["body"], box["lines"]
    before = await _configurations(db_session)
    assert await line_config.freeze_binding(db_session, body, _bound(box, "400", "600")) == 0
    bind(body, box["weight"]["400"], box["weight"]["600"])
    await db_session.flush()
    assert await _configurations(db_session) == before
    assert [(part.id, qty) for part, qty in await part_stock.line_composition_of(db_session, lines["600"])] == [
        (body.id, 2)
    ]


@pytest.mark.asyncio
async def test_narrowing_a_binding_preserves_the_captured_count(db_session):
    box = await _box(db_session, bound=("400", "600"))
    body, lines = box["body"], box["lines"]
    before = await _configurations(db_session)
    assert await line_config.freeze_binding(db_session, body, _bound(box, "400")) == 0
    bind(body, box["weight"]["400"])
    await db_session.flush()
    assert await _configurations(db_session) == before
    for line in lines.values():
        assert [(part.id, qty) for part, qty in await part_stock.line_composition_of(db_session, line)] == [
            (body.id, 2)
        ]


@pytest.mark.asyncio
async def test_a_binding_change_that_would_merge_two_positions_is_refused_and_writes_nothing(db_session):
    """A position saved without a body while body came with 600, and one saved after body
    left 600: bringing body back to 600 would freeze the second into the first's key."""
    box = await _box(db_session, bound=("400", "600"))
    body, choose_600 = box["body"], {box["group"].id: box["weight"]["600"].id}
    await _position(db_session, box, choose_600, counts={body.id: 0})
    await line_config.freeze_binding(db_session, body, _bound(box, "400"))
    # Saved after the freeze and before the new binding is written: 600 without body is
    # a closed combination no door saves (spec product-part-variant-combinations, п. 10).
    saved_after = await _line(db_session, box["project"], box["product"], choose_600)
    bind(body, box["weight"]["400"])
    await db_session.flush()
    await _position(db_session, box, choose_600)
    await db_session.commit()
    before = await _configurations(db_session)
    with pytest.raises(line_config.LineConfigError) as err:
        await line_config.freeze_binding(db_session, body, _bound(box, "400", "600"))
    assert err.value.status == 409
    assert str(err.value) == "That change would make two stock positions the same configuration"
    assert await _configurations(db_session) == before
    assert await _counts(db_session, saved_after.id) == {}


@pytest.mark.asyncio
async def test_a_change_in_one_group_preserves_all_captured_kits(db_session):
    """Saved kits retain body from the original unbound catalog, across two groups."""
    product = Product(name="Jar")
    db_session.add(product)
    await db_session.flush()
    weight, (w400, w600, _w1200) = await _group(db_session, product, "Weight", ["400", "600", "1200"])
    view, (solid, mesh) = await _group(db_session, product, "View", ["solid", "mesh"])
    body = bind(ProductPart(product_id=product.id, kind="printed", name="body", name_key="body", qty_per_unit=2))
    db_session.add(body)
    project = Project(name="O")
    db_session.add(project)
    await db_session.flush()
    # The lines are saved while body is unbound (every combination open), the binding comes
    # after: 600 + mesh names no part and is closed to a new line (spec
    # product-part-variant-combinations, п. 10, 14).
    await slice_parts(db_session, product.id, [body])
    moves = await _line(db_session, project, product, {weight.id: w600.id, view.id: solid.id})
    stays = await _line(db_session, project, product, {weight.id: w400.id, view.id: solid.id})
    never = await _line(db_session, project, product, {weight.id: w600.id, view.id: mesh.id})
    bind(body, w400, w600, solid)
    await db_session.commit()
    narrowed = {weight.id: frozenset({w400.id}), view.id: frozenset({solid.id})}
    before = await _configurations(db_session)
    assert await line_config.freeze_binding(db_session, body, narrowed) == 0
    bind(body, w400, solid)
    await db_session.flush()
    assert await _configurations(db_session) == before
    for line in (moves, stays, never):
        assert [(part.id, qty) for part, qty in await part_stock.line_composition_of(db_session, line)] == [
            (body.id, 2)
        ]


@pytest.mark.asyncio
async def test_a_line_that_already_counts_the_part_is_left_alone(db_session):
    """A saved line keeps its explicit count while another keeps its original default."""
    # Every line saved while body is unbound, then body bound to 400 (see ``_box``): the
    # counted line's 600 is a closed combination no door saves now — its count does not open it.
    box = await _box(db_session, bound=())
    body, lines = box["body"], box["lines"]
    counted = ProjectLine(project_id=box["project"].id, product_id=box["product"].id, quantity=1)
    db_session.add(counted)
    await db_session.flush()
    await line_config.seed_line(
        db_session, counted, choices={box["group"].id: box["weight"]["600"].id}, counts={body.id: 3}
    )
    bind(body, box["weight"]["400"])
    await db_session.commit()
    before = await _configurations(db_session)
    assert await line_config.freeze_binding(db_session, body, _bound(box, "400", "600")) == 0
    bind(body, box["weight"]["400"], box["weight"]["600"])
    await db_session.flush()
    assert await _configurations(db_session) == before
    for line, expected in ((lines["600"], 2), (counted, 3)):
        assert [(part.id, qty) for part, qty in await part_stock.line_composition_of(db_session, line)] == [
            (body.id, expected)
        ]


@pytest.mark.asyncio
async def test_a_group_with_no_options_is_no_condition(db_session):
    """An empty group in the new binding means «any», never «none»: an unbound body
    handed ``{weight: ∅}`` is still in every kit, and nothing freezes."""
    box = await _box(db_session, bound=())
    before = await _configurations(db_session)
    assert await line_config.freeze_binding(db_session, box["body"], {box["group"].id: frozenset()}) == 0
    assert await _configurations(db_session) == before
