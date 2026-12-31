"""The groups of an order's line: which parts one project can hold, of whose files, and what is there already
(spec drukarmy-prepare §1–§2, §5)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.library import file_name_visible
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product_variant import ProductPartOption, ProductVariantGroup, ProductVariantOption
from backend.app.models.project_line import ProjectLine
from backend.app.schemas.product import PartPrintParamsIn
from backend.app.services import line_config, order_print_groups
from backend.app.services.assembly import job as assembly_job
from backend.app.services.order_print_groups import Reader, print_groups
from backend.app.services.part_print_params import by_person
from backend.app.services.preview_protocol import STEP_PRINT_INPUT_BYTES
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401
from backend.tests.unit.services.test_product_composition import counting_statements

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ROUGH = {"layer_height": 0.3, "wall_loops": 3, "infill_percent": 15, "materials": ["PLA", "PETG"]}
FINE = {"layer_height": 0.2, "wall_loops": 4, "infill_percent": 100, "materials": ["TPU"]}
EVERYTHING = Reader(user_id=None, sees=lambda _file: True, sees_all=True)


async def of_line(shop: Shop, reader: Reader = EVERYTHING, line=None):  # noqa: F811
    """The line's groups, read as a request does: by a session of its own."""
    await shop.db.commit()
    async with AsyncSession(shop.db.bind) as db:
        answer = await print_groups(db, (line or shop.line).project_id, reader)
    return next(entry for entry in answer.lines if entry.line_id == (line or shop.line).id)


async def only(shop: Shop, reader: Reader = EVERYTHING, line=None):  # noqa: F811
    (group,) = (await of_line(shop, reader, line)).groups
    return group


def parts(group) -> dict[str, tuple]:
    """Part → its count per kit, what is left, and its files with theirs."""
    return {part.name: (part.per, part.left, [(file.name, file.count) for file in part.files]) for part in group.parts}


def states(line) -> list[tuple]:
    return [(group.state, {part.name: part.state for part in group.parts}) for group in line.groups]


async def models(shop: Shop) -> tuple[LibraryFile, LibraryFile]:  # noqa: F811
    return await shop.model("body.stl"), await shop.model("lid.stl")


async def in_two_ways(shop: Shop) -> None:  # noqa: F811
    shop.body.print_params, shop.lid.print_params = ROUGH, FINE
    await models(shop)


async def test_a_take_of_two_settings_is_two_groups(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    body, lid = await models(shop)
    shop.body.print_params, shop.lid.print_params = ROUGH, FINE
    rough, fine = await shop.theirs("body.stl", shop.body, ROUGH), await shop.theirs("lid.stl", shop.lid, FINE)
    await shop.copy(rough, maker, body)
    await shop.copy(fine, maker, lid)
    await shop.taken(maker, [(rough, 1), (fine, 1)])
    line = await of_line(shop)
    assert [(group.number, list(parts(group))) for group in line.groups] == [(1, ["body"]), (2, ["lid"])]
    assert [group.params.layer_height for group in line.groups] == [0.3, 0.2]
    assert [group.parts[0].files[0].drukarmy_file for group in line.groups] == [rough.id, fine.id]
    assert len({group.key for group in line.groups}) == 2
    assert [group.key for group in line.groups] == [group.key for group in (await of_line(shop)).groups]
    assert (line.product_name, line.mode, line.no_model, line.files_with) == ("Рукоятка", "product", [], None)


async def test_without_parameters_there_is_one_group(shop: Shop):  # noqa: F811
    await models(shop)
    group = await only(shop)
    assert group.params is None and group.infill_unread is False
    assert parts(group) == {"body": (1, 10, [("body.stl", 1)]), "lid": (1, 10, [("lid.stl", 1)])}


async def test_the_counts_are_the_lines_kit(shop: Shop):  # noqa: F811
    """The variant's own count, a count changed in this order, a part at zero, one that is bought."""
    await models(shop)
    await shop.part("пружина", "пружина", per=2, kind="purchased")
    hook = await shop.part("hook", "hook.stl", per=1)
    await shop.model("hook.stl")
    size = ProductVariantGroup(product_id=shop.product.id, name="Колір")
    shop.db.add(size)
    await shop.db.flush()
    white, black = (ProductVariantOption(group_id=size.id, name=name, position=n) for n, name in enumerate("бч"))
    shop.db.add_all([white, black])
    await shop.db.flush()
    size.default_option_id = white.id
    shop.db.add_all(
        [
            ProductPartOption(part_id=shop.body.id, option_id=black.id, group_id=size.id, qty=4),
            ProductPartOption(part_id=shop.body.id, option_id=white.id, group_id=size.id),
        ]
    )
    await shop.db.commit()
    await shop.db.refresh(shop.body, ["option_links"])
    order, line = await shop.order_of(shop.product, 3, choices={size.id: black.id}, counts={shop.lid.id: 0})
    group = await only(shop, line=line)
    assert parts(group) == {"body": (4, 12, [("body.stl", 4)]), "hook": (1, 3, [("hook.stl", 1)])}
    assert (await of_line(shop, line=line)).variant == "ч"
    assert hook.id in [part.part_id for part in group.parts] and order.id == line.project_id


async def test_a_parts_line_has_what_is_left(shop: Shop):  # noqa: F811
    await models(shop)
    _order, line = await shop.order_of(shop.product, 1, mode="parts", counts={shop.lid.id: 7})
    answer = await of_line(shop, line=line)
    assert (answer.mode, answer.variant) == ("parts", None)
    assert parts(answer.groups[0]) == {"lid": (7, 7, [("lid.stl", 7)])}
    await printed(shop, {"lid.stl": 3}, line)
    assert parts(await only(shop, line=line)) == {"lid": (7, 4, [("lid.stl", 4)])}
    await printed(shop, {"lid.stl": 4}, line)
    assert parts(await only(shop, line=line)) == {"lid": (7, 0, [("lid.stl", 7)])}, "more of it is all of it again"


async def printed(shop: Shop, objects: dict[str, int], line=None, *, status: str = "completed", bad: int = 0):  # noqa: F811
    line = line or shop.line
    shop.sets += 1
    archive = PrintArchive(
        filename=f"p{shop.sets}.gcode.3mf",
        file_path="",
        file_size=0,
        status=status,
        project_id=line.project_id,
        project_line_id=line.id,
        library_file_id=(await shop.sliced(objects)).id,
        plate_index=1,
        source_content_hash="a" * 64,
    )
    shop.db.add(archive)
    await shop.db.flush()
    for key, count in objects.items():
        shop.db.add(PrintArchivePart(archive_id=archive.id, name=key, name_key=key, quantity=count, defective=bad))
    await shop.db.commit()


async def test_a_file_renamed_in_the_library_is_found_by_its_number(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    renamed, theirs = await shop.model("щось інше.stl"), await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, renamed)
    await shop.taken(maker, [(theirs, 1)])
    line = await of_line(shop)
    assert parts(line.groups[0]) == {"body": (1, 10, [("щось інше.stl", 1)])}
    assert line.groups[0].parts[0].files[0].library_file_id == renamed.id
    assert line.no_model == [shop.lid.id]


async def test_a_part_the_request_does_not_have_uses_the_products_file(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    body, lid = await models(shop)
    theirs = await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, body)
    await shop.taken(maker, [(theirs, 1)])
    files = {part.name: part.files[0] for part in (await only(shop)).parts}
    assert (files["body"].drukarmy_file, files["body"].library_file_id) == (theirs.id, body.id)
    assert (files["lid"].drukarmy_file, files["lid"].library_file_id) == (None, lid.id)


async def test_what_the_request_asks_otherwise_is_said(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    body, _lid = await models(shop)
    shop.body.print_params = ROUGH
    theirs = await shop.theirs("body.stl", shop.body, {**ROUGH, "layer_height": 0.24, "weight_g": 12})
    await shop.copy(theirs, maker, body)
    await shop.taken(maker, [(theirs, 1)])
    group = (await of_line(shop)).groups[0]
    (file,) = group.parts[0].files
    assert (group.params.layer_height, file.asked.layer_height, file.asked.weight_g) == (0.3, 0.24, None)
    await shop.db.refresh(shop.body)
    assert shop.body.print_params == ROUGH


async def test_parameters_a_person_typed_are_of_the_whole_part(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    left, right = await shop.model("left.stl"), await shop.model("right.stl")
    pair = await shop.part("гак", "left.stl", per=6)
    pair.aliases = ["left.stl", "right.stl"]
    pair.print_params = by_person(FINE, PartPrintParamsIn(layer_height=0.16, materials=["PETG"]))
    one, two = await shop.theirs("left.stl", pair, ROUGH), await shop.theirs("right.stl", pair, FINE)
    await shop.copy(one, maker, left)
    await shop.copy(two, maker, right)
    _order, line = await shop.order_of(shop.product, 10)
    await shop.taken(maker, [(one, 4), (two, 2)], line)
    (group,) = [entry for entry in (await of_line(shop, line=line)).groups if "гак" in parts(entry)]
    assert (group.params.layer_height, parts(group)["гак"]) == (0.16, (6, 60, [("left.stl", 4), ("right.stl", 2)]))
    asked = [entry.asked.layer_height for part in group.parts for entry in part.files if part.name == "гак"]
    assert asked == [0.3, 0.2]  # what PrintArmy wants of each is still said


async def test_a_part_whose_files_ask_different_things_stands_twice(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    left, right = await shop.model("left.stl"), await shop.model("right.stl")
    pair = await shop.part("гак", "left.stl", per=6)
    pair.aliases = ["left.stl", "right.stl"]
    pair.print_params = {**FINE, "source": {"from": "drukarmy"}}
    one, two = await shop.theirs("left.stl", pair, ROUGH), await shop.theirs("right.stl", pair, FINE)
    await shop.copy(one, maker, left)
    await shop.copy(two, maker, right)
    _order, line = await shop.order_of(shop.product, 10)
    await shop.taken(maker, [(one, 4), (two, 2)], line)
    await shop.sliced({"left.stl": 4}, layer=0.3)
    rough, fine = (await of_line(shop, line=line)).groups
    assert parts(rough)["гак"] == (6, 60, [("left.stl", 4)]) and parts(fine)["гак"] == (6, 60, [("right.stl", 2)])
    assert (rough.state, rough.plates[0].counts) == ("sliced", {pair.id: 4})
    assert (fine.state, fine.plates) == ("no_plate", []), "a plate of the other file makes none of this one"


async def test_files_that_no_longer_add_up_go_to_the_first(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    left, right = await shop.model("left.stl"), await shop.model("right.stl")
    pair = await shop.part("гак", "left.stl", per=5)
    pair.aliases = ["left.stl", "right.stl"]
    one, two = await shop.theirs("left.stl", pair), await shop.theirs("right.stl", pair)
    await shop.copy(one, maker, left)
    await shop.copy(two, maker, right)
    _order, line = await shop.order_of(shop.product, 10)
    await shop.taken(maker, [(one, 4), (two, 2)], line)
    (hook,) = (await only(shop, line=line)).parts
    assert [(file.name, file.count) for file in hook.files] == [("left.stl", 5)] and hook.others == ["right.stl"]


async def test_states(shop: Shop):  # noqa: F811
    await models(shop)
    assert states(await of_line(shop)) == [("no_plate", {"body": "no_plate", "lid": "no_plate"})]
    project = await shop.assembled({"body.stl": 2, "lid.stl": 1}, folder=shop.linked)
    line = await of_line(shop)
    assert states(line) == [("assembled", {"body": "assembled", "lid": "assembled"})]
    (plate,) = line.groups[0].plates
    assert (plate.library_file_id, plate.name, plate.state) == (project.id, project.filename, "assembled")
    assert plate.counts == {shop.body.id: 2, shop.lid.id: 1}
    sliced = await shop.sliced({"body.stl": 1})
    line = await of_line(shop)
    assert states(line) == [("assembled", {"body": "sliced", "lid": "assembled"})]
    assert [(plate.library_file_id, plate.state) for plate in line.groups[0].plates] == [
        (sliced.id, "sliced"),
        (project.id, "assembled"),
    ]
    await shop.sliced({"lid.stl": 1})
    assert states(await of_line(shop)) == [("sliced", {"body": "sliced", "lid": "sliced"})]


async def test_the_plates_of_one_file_are_one(shop: Shop):  # noqa: F811
    await models(shop)
    each = [
        {
            "index": n,
            "printable_objects": {"1": name},
            "print_time_seconds": 60,
            "filaments": [{"slot_id": 1, "type": "PLA"}],
        }
        for n, name in enumerate(("body.stl", "lid.stl"), 1)
    ]
    file = await shop.sliced({}, meta={"plates": each, "is_multi_plate": True})
    group = await only(shop)
    assert [(plate.library_file_id, plate.counts) for plate in group.plates] == [
        (file.id, {shop.body.id: 1, shop.lid.id: 1})
    ]


async def test_a_plate_of_another_material(shop: Shop):  # noqa: F811
    await models(shop)
    shop.line.material = "PETG"
    await shop.sliced({"body.stl": 1}, material="PLA")
    await shop.assembled({"lid.stl": 1}, folder=shop.linked, material="ABS")
    group = await only(shop)
    assert {part.name: (part.state, part.wrong_material) for part in group.parts} == {
        "body": ("no_plate", ["PLA"]),
        "lid": ("no_plate", ["ABS"]),
    }
    assert group.plates == []
    await shop.sliced({"body.stl": 1}, material="PETG")
    group = await only(shop)
    assert (group.parts[0].state, group.parts[0].wrong_material) == ("sliced", [])


async def test_the_lines_material_does_not_divide_it(shop: Shop):  # noqa: F811
    await models(shop)
    shop.body.print_params, shop.lid.print_params = {"materials": ["PLA"]}, {"materials": ["PETG"]}
    assert len((await of_line(shop)).groups) == 2
    shop.line.material = "PETG"
    line = await of_line(shop)
    assert len(line.groups) == 1 and line.material == "PETG"


async def test_a_line_without_a_material_counts_abs_with_a_warning(shop: Shop):  # noqa: F811
    await models(shop)
    shop.body.print_params = shop.lid.print_params = {"materials": ["PLA", "PETG"]}
    await shop.sliced({"body.stl": 1, "lid.stl": 1}, material="ABS")
    group = await only(shop)
    assert (group.state, group.plates[0].materials) == ("sliced", ["ABS"])
    await shop.sliced({"body.stl": 2}, material="PETG")
    assert sorted(plate.materials for plate in (await only(shop)).plates) == [[], ["ABS"]]


async def test_another_layer_and_an_earlier_version_are_said(shop: Shop):  # noqa: F811
    body, lid = await models(shop)
    shop.body.print_params = shop.lid.print_params = {"layer_height": 0.2}
    project = await shop.assembled({"body.stl": 1, "lid.stl": 1}, folder=shop.linked)
    sliced = await shop.sliced(
        {"body.stl": 1, "lid.stl": 1}, layer=0.28, meta={"sliced_from_library_file_id": project.id}
    )
    other = await shop.sliced({"lid.stl": 1})
    day = datetime(2026, 5, 1)
    made_on = {body: 0, lid: 0, project: 1, sliced: 9, other: 1}
    for file, made in ((file, day + timedelta(days)) for file, days in made_on.items()):
        await shop.db.execute(update(LibraryFile).where(LibraryFile.id == file.id).values(created_at=made))
    assert {p.library_file_id: (p.layer, p.outdated) for p in (await only(shop)).plates} == {
        project.id: (None, False),
        sliced.id: (0.28, False),
        other.id: (None, False),
    }
    shop.db.add(
        LibraryFileVersion(
            library_file_id=body.id, file_hash="b" * 64, file_size=1, origin="upload", created_at=day + timedelta(5)
        )
    )
    assert {p.library_file_id: (p.layer, p.outdated) for p in (await only(shop)).plates} == {
        project.id: (None, True),
        sliced.id: (0.28, True),  # sliced after the new version, of a project made before it
        other.id: (None, False),  # no body on it
    }


async def test_a_model_that_came_after_the_plate_is_no_other_version(shop: Shop):  # noqa: F811
    """Two people take one variant: the second one's copies are younger than the first one's plate."""
    maker, colleague = await shop.person("maker"), await shop.person("colleague")
    theirs = [await shop.theirs("body.stl", shop.body), await shop.theirs("lid.stl", shop.lid)]
    plate = await shop.sliced({"body.stl": 1, "lid.stl": 1}, created_by_id=maker.id)
    day = datetime(2026, 5, 1)
    for person, days in ((maker, 0), (colleague, 3)):
        for of in theirs:
            file = await shop.model(of.library_name, created_by_id=person.id)
            await shop.copy(of, person, file)
            made = update(LibraryFile).where(LibraryFile.id == file.id).values(created_at=day + timedelta(days))
            await shop.db.execute(made)
    await shop.db.execute(update(LibraryFile).where(LibraryFile.id == plate.id).values(created_at=day + timedelta(1)))
    await shop.taken(colleague, [(of, 1) for of in theirs])
    for person in (maker, colleague):
        group = await only(shop, Reader(user_id=person.id, sees=lambda _file: True, sees_all=True))
        assert [(one.library_file_id, one.outdated) for one in group.plates] == [(plate.id, False)]


async def test_a_project_the_slicer_saved_is_not_assembled(shop: Shop):  # noqa: F811
    """What is sliced of it joins no product by itself, so nothing is said to wait for that here."""
    await models(shop)
    each = [{"index": 1, "printable_objects": {"1": "body.stl", "2": "lid.stl"}, "filaments": []}]
    await shop.linked_file("my jar.3mf", "3mf", file_metadata={"plates": each})
    line = await of_line(shop)
    assert states(line) == [("no_plate", {"body": "no_plate", "lid": "no_plate"})]
    assert line.groups[0].plates == []


async def test_a_plate_deleted_in_the_middle_of_the_read_is_left_out(shop: Shop, monkeypatch):  # noqa: F811
    await models(shop)
    gone, stays = await shop.sliced({"body.stl": 1}), await shop.sliced({"lid.stl": 1})
    read = order_print_groups.models_since

    async def after_a_deletion(db, file_ids):
        return {file_id: at for file_id, at in (await read(db, file_ids)).items() if file_id != gone.id}

    monkeypatch.setattr(order_print_groups, "models_since", after_a_deletion)
    assert [plate.library_file_id for plate in (await only(shop)).plates] == [stays.id]


async def test_left_is_the_plans_outstanding(shop: Shop):  # noqa: F811
    await models(shop)
    await printed(shop, {"body.stl": 3, "lid.stl": 3}, bad=1)
    queued = await shop.sliced({"body.stl": 2})
    shop.db.add(
        AutoQueueItem(
            library_file_id=queued.id,
            plate_id=1,
            status="pending",
            project_id=shop.order.id,
            project_line_id=shop.line.id,
        )
    )
    await printed(shop, {"lid.stl": 1}, status="printing")
    left = {part.part_id: part.left for part in (await only(shop)).parts}
    assert left == (await shop.plan()).outstanding_before == {shop.body.id: 6, shop.lid.id: 7}


async def test_the_second_take_of_a_variant_is_sliced_at_once(shop: Shop):  # noqa: F811
    await models(shop)
    await shop.sliced({"body.stl": 1, "lid.stl": 1})
    _order, again = await shop.order_of(shop.product, 4)
    assert (await only(shop, line=again)).state == "sliced"


async def test_a_reader_of_own_files_only(shop: Shop):  # noqa: F811
    maker, other, third = [await shop.person(name) for name in ("maker", "other", "third")]
    body, lid = [
        await shop.model(name, created_by_id=person.id) for name, person in (("body.stl", maker), ("lid.stl", third))
    ]
    theirs = await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, body)
    await shop.taken(maker, [(theirs, 1)])
    plate = await shop.sliced({"body.stl": 1}, created_by_id=maker.id)
    await shop.db.commit()

    def reader(user) -> Reader:
        return Reader(user_id=user.id, sees=lambda file: file_name_visible(file, user, "own"), sees_all=False)

    line = await of_line(shop, reader(other))
    group = line.groups[0]
    assert [(part.name, part.files[0].problem) for part in group.parts] == [("body", "hidden"), ("lid", "hidden")]
    assert (line.files_with, group.plates[0].hidden, group.state) == ("maker", True, "no_plate")
    said = json.dumps(line.model_dump(mode="json"), ensure_ascii=False)
    assert not [secret for secret in (body.filename, lid.filename, plate.filename) if secret in said]
    assert set(re.findall(r'"library_file_id": (\w+)', said)) == {"null"}

    line = await of_line(shop, reader(maker))
    files = {part.name: part.files[0] for part in line.groups[0].parts}
    assert files["body"].library_file_id == body.id and files["lid"].problem == "hidden"
    assert line.files_with is None


async def test_a_visible_copy_of_a_colleague_counts(shop: Shop):  # noqa: F811
    maker, other = await shop.person("maker"), await shop.person("other")
    theirs = await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, None, "loading")
    copied = await shop.model("body.stl", created_by_id=other.id, join=False)
    await shop.copy(theirs, other, copied)
    await shop.taken(maker, [(theirs, 1)])
    (file,) = (await only(shop)).parts[0].files
    assert (file.library_file_id, file.problem) == (copied.id, None)


@pytest.mark.parametrize(
    ("state", "problem"),
    [("waiting", "not_loaded"), ("failed", "not_loaded"), ("withheld", "not_loaded"), (None, "not_loaded")],
)
async def test_a_file_that_did_not_arrive(shop: Shop, state, problem):  # noqa: F811
    """A copy nobody is loading any more is one that did not arrive."""
    maker = await shop.person("maker")
    theirs = await shop.theirs("body.stl", shop.body)
    if state is not None:
        await shop.copy(theirs, maker, None, state)
    await shop.taken(maker, [(theirs, 1)])
    (file,) = (await only(shop)).parts[0].files
    assert (file.library_file_id, file.name, file.problem) == (None, "body.stl", problem)
    nobody = Reader(user_id=None, sees=lambda _file: False, sees_all=False)
    (file,) = (await only(shop, nobody)).parts[0].files
    assert (file.name, file.problem) == (None, problem)


async def test_a_file_on_its_way_is_loading(shop: Shop, monkeypatch):  # noqa: F811
    maker = await shop.person("maker")
    theirs = await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, None, "loading")
    await shop.taken(maker, [(theirs, 1)])
    monkeypatch.setattr(order_print_groups.drukarmy_files.file_runtime, "holds", lambda _copy: True)
    assert (await only(shop)).parts[0].files[0].problem == "loading"


async def test_a_newer_file_of_theirs_is_said(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    theirs, day = await shop.theirs("body.stl", shop.body), datetime(2026, 5, 1)
    await shop.copy(theirs, maker, await shop.model("body.stl"), da_updated_at=day, newest_at=day + timedelta(1))
    await shop.taken(maker, [(theirs, 1)])
    (file,) = (await only(shop)).parts[0].files
    assert (file.newer, file.problem) == (True, None)


async def test_when_the_copies_are_gone_the_products_file_is_used(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    theirs, body = await shop.theirs("body.stl", shop.body), await shop.model("body.stl")
    await shop.taken(maker, [(theirs, 1)])
    (file,) = (await only(shop)).parts[0].files
    assert (file.library_file_id, file.count, file.problem) == (body.id, 1, None)


async def test_step_over_64_mb_and_without_support(shop: Shop, monkeypatch):  # noqa: F811
    shop.body.aliases, shop.lid.aliases = ["body.stl", "body.obj", "body.step"], ["lid.stl", "lid.stp"]
    big = await shop.model("body.step")
    small = await shop.model("lid.stp")
    await shop.db.execute(
        update(LibraryFile).where(LibraryFile.id == big.id).values(file_size=STEP_PRINT_INPUT_BYTES + 1)
    )
    monkeypatch.setattr(assembly_job, "cad_installed", lambda: True)
    files = [part.files[0] for part in (await only(shop)).parts]
    assert [(file.library_file_id, file.name, file.problem) for file in files] == [
        (big.id, "body.step", "too_large"),
        (small.id, "lid.stp", None),
    ]
    monkeypatch.setattr(assembly_job, "cad_installed", lambda: False)
    assert [part.files[0].problem for part in (await only(shop)).parts] == ["too_large", "no_step"]
    mesh = await shop.model("body.obj")
    assert (await only(shop)).parts[0].files[0].library_file_id == mesh.id, "one that can be assembled is taken"


async def test_3mf_archive_and_purchased_parts_are_in_no_group(shop: Shop):  # noqa: F811
    maker = await shop.person("maker")
    await shop.part("гвинт", "гвинт", kind="purchased")
    body = await shop.linked_file("body.3mf", "3mf", file_metadata={"plates": []})
    theirs, packed = await shop.theirs("body.3mf", shop.body), await shop.theirs("все.zip", None, printable=False)
    await shop.copy(theirs, maker, body)
    await shop.taken(maker, [(theirs, 1), (packed, 1)])
    line = await of_line(shop)
    assert line.groups == [] and line.no_model == [shop.body.id, shop.lid.id]


async def test_an_object_a_person_named_is_known(shop: Shop):  # noqa: F811
    """By a name of the part, as a printed one is; two parts of one name are nobody's."""
    file = await shop.model("12345_BODY.STL")
    assert parts((await of_line(shop)).groups[0]) == {"body": (1, 10, [(file.filename, 1)])}


async def test_a_completed_order_is_not_active(shop: Shop):  # noqa: F811
    await models(shop)
    await shop.db.commit()
    assert (await print_groups(shop.db, shop.order.id, EVERYTHING)).active is True
    shop.order.status = "completed"
    await shop.db.commit()
    answer = await print_groups(shop.db, shop.order.id, EVERYTHING)
    assert answer.active is False and answer.order_code == f"OR-{shop.order.id:04}" and len(answer.lines) == 1
    assert await print_groups(shop.db, 987654, EVERYTHING) is None


async def test_statements_do_not_grow_with_lines(shop: Shop, test_engine):  # noqa: F811
    maker = await shop.person("maker")
    body, _lid = await models(shop)
    theirs = await shop.theirs("body.stl", shop.body)
    await shop.copy(theirs, maker, body)
    await shop.taken(maker, [(theirs, 1)])
    await shop.assembled({"body.stl": 1}, folder=shop.linked)

    async def statements() -> int:
        await shop.db.commit()
        with counting_statements(test_engine) as seen:
            await print_groups(shop.db, shop.order.id, EVERYTHING)
        return len(seen)

    before = await statements()
    for quantity in (2, 3, 4):
        line = ProjectLine(project_id=shop.order.id, product_id=shop.product.id, quantity=quantity)
        shop.db.add(line)
        await shop.db.flush()
        await line_config.seed_line(shop.db, line, choices=None, counts=None, unsliced_ok=True)
    assert await statements() == before


async def test_the_door(shop: Shop, committing_client):  # noqa: F811
    file = await shop.model("body.stl")
    await shop.db.commit()
    said = await committing_client.get(f"/api/v1/projects/{shop.order.id}/print-groups")
    assert said.status_code == 200, said.text
    (line,) = said.json()["lines"]
    assert line["groups"][0]["parts"][0]["files"][0]["library_file_id"] == file.id
    assert (await committing_client.get("/api/v1/projects/987654/print-groups")).status_code == 404
    anonymous = await committing_client.get(
        f"/api/v1/projects/{shop.order.id}/print-groups", headers={"Authorization": ""}
    )
    assert anonymous.status_code == 401
