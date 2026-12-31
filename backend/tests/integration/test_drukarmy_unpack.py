"""A loaded 3MF of PrintArmy's becomes the parts of its orders (spec drukarmy-files, §2 «Як він стає деталями»).

A take makes its order before the files are here, with one part for the whole of a ready 3MF. When the file has
come, BamDude puts what stands on its plates in that part's place: in the product, and in every active order whose
line still has it. The passes are the runtime's, made by hand here. The same tests run on PostgreSQL
(``test_drukarmy_unpack_postgres.py``).
"""

from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select, update

from backend.app.api.routes.library import to_absolute_path
from backend.app.i18n import set_language_cache
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPart
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.services import (
    drukarmy_unpack,
    line_config,
    order_recount,
    product_gate,
)
from backend.app.services.drukarmy_files import file_runtime
from backend.app.services.drukarmy_restore import HELD
from backend.app.services.order_metrics import grouped_figures
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import SMALL
from backend.tests.integration.test_drukarmy_connection import _connect, clock  # noqa: F401
from backend.tests.integration.test_drukarmy_files import Depot, loads_after_the_answer, states
from backend.tests.integration.test_drukarmy_takes import API, REQUEST, RIGHTS, card
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_product_merge_orders import line_kit
from backend.tests.unit.test_plate_objects import project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SET, LID, BODY = "набір.3mf", "кришка", "корпус"
FOUR = [LID, LID], [LID, LID, BODY]  # two plates
V1, V2 = "2026-05-02T10:00:00", "2026-12-20T10:00:00"
NEWER = {"stl_file_updated_at": f"{V2}Z"}
KIT = {LID: 4, BODY: 1}


async def recounts(client, line: ProjectLine, **actual: int) -> None:
    """A person counted what lies ready by hand and found other numbers: from then on the kit of the line stays,
    until the count is taken back."""
    path = f"/api/v1/projects/{line.project_id}/lines/{line.id}/recount"
    shown = (await client.get(path)).json()
    ids = {part["name"]: part["part_id"] for part in shown["parts"]}
    parts = [{"part_id": ids[name], "actual": count} for name, count in actual.items()]
    answer = await client.post(path, json={"expected_token": shown["token"], "reason": "полічено", "parts": parts})
    assert answer.status_code == 200, answer.text


class Bench(Depot):
    """The maker's farm whose requests have ready 3MFs."""

    folder: Path
    people: dict[str, str]

    def ready(self, *plates, name: str = SET, qty: int = 1, at: int = 0, settings=None, **changes) -> dict:
        """A ready 3MF in a request's list, with these objects on its plates."""
        path = project(self.folder / "made.3mf", [list(plate) for plate in plates], settings=settings)
        return self.keeps(name, path.read_bytes(), qty=qty, at=at, **changes)

    def project_bytes(self, *plates) -> bytes:
        return project(self.folder / "made.3mf", [list(plate) for plate in plates]).read_bytes()

    def unread(self) -> dict:
        """A 3MF that has no plates: no slicer of ours saved it."""
        plain = self.folder / "plain.3mf"
        with zipfile.ZipFile(plain, "w") as archive:
            archive.writestr("3D/3dmodel.model", '<model><build><item objectid="1"/></build></model>')
        return self.keeps(SET, plain.read_bytes())

    async def taken(self, *files: dict, request: int = REQUEST, variant=None, quantity: int = 20) -> dict:
        """An order with its files loaded."""
        self.shows(card(request, variant=variant), *files)
        out = await self.take(quantity, request)
        await self.come(out)
        return out

    async def unloaded(self, request: int = REQUEST) -> dict:
        """An order made while the storage is away: nobody knows yet what its file holds."""
        listed = self.ready(*FOUR)
        self.fake.files.clear()
        out = await self.taken(listed, request=request)
        assert states(await self.block(out)) == {SET: ("failed", "unreachable")}
        return out

    async def loads(self, out: dict, request: int = REQUEST) -> None:
        """The storage is back, and the order's person asks again."""
        self.shows(card(request), self.ready(*FOUR))
        assert states(await self.again(out)) == {SET: ("ready", None)}

    async def renews(self, out: dict, *files: dict) -> None:
        """PrintArmy has changed the files, and the order's person takes them."""
        self.shows(card(), *files)
        answer = await self.client.post(f"{API}/orders/{out['project_id']}/files", params={"newer": True})
        assert answer.status_code == 200, answer.text
        await self.come(out)

    async def two(self) -> tuple[dict, dict]:
        """Two orders of one product, both with a part for the file that has just come."""
        first, second = await self.unloaded(), await self.unloaded(7)
        await self.loads(first)
        return first, second

    async def opens(self) -> int:
        return await drukarmy_unpack.runtime.pass_once()

    # --- what became of it ---
    async def row(self, out: dict) -> DrukArmyTake:
        (row,) = await self.all(DrukArmyTake, DrukArmyTake.da_id == out["take_id"])
        return row

    async def line(self, out: dict) -> ProjectLine:
        return (await self.all(ProjectLine, ProjectLine.project_id == out["project_id"]))[0]

    async def kit(self, out: dict) -> dict[str, int]:
        """What a unit of the order takes, by the parts' names."""
        kit = await line_kit(self.db, (await self.line(out)).id)
        await self.db.commit()
        return kit

    async def parts(self) -> dict[str, int]:
        """The product's own counts."""
        parts = {part.name: part.qty_per_unit for part in await self.all(ProductPart)}
        await self.db.commit()
        return parts

    async def entry(self, out: dict, name: str = SET) -> dict:
        """What the take remembers of its 3MF."""
        (row,) = await self.all(DrukArmyProductFile, DrukArmyProductFile.da_name == name)
        entry = ((await self.row(out)).contents or {}).get(str(row.id))
        await self.db.commit()
        return entry

    async def journal(self, out: dict) -> list[dict]:
        events = await self.all(ProjectEvent, ProjectEvent.project_id == out["project_id"])
        await self.db.commit()
        assert "line_configured" not in {event.kind for event in events}
        return [event.payload for event in events if event.kind == "drukarmy_opened_up"]

    # --- what somebody does meanwhile ---
    async def edits(self, out: dict, part: str, qty: int) -> None:
        """A person changes a count of the order's line."""
        line = await self.line(out)
        (row,) = await self.all(ProductPart, ProductPart.name == part, ProductPart.product_id == line.product_id)
        await line_config.set_configuration(self.db, line, choices={}, counts={}, actor=None, edits={row.id: qty})
        await self.db.execute(ProjectEvent.__table__.delete().where(ProjectEvent.kind == "line_configured"))
        await self.db.commit()

    async def by_hand(self, out: dict, quantity: int = 5) -> dict:
        """An order of the same product nobody took at PrintArmy."""
        line = await self.line(out)
        made = Project(name="Власне", status="active")
        self.db.add(made)
        await self.db.flush()
        row = ProjectLine(project_id=made.id, product_id=line.product_id, quantity=quantity, mode="product")
        self.db.add(row)
        await self.db.flush()
        config = (await line_config.load_line_configs(self.db, [line.id])).get(line.id)
        await line_config.seed_line(self.db, row, choices=config.choices, counts=None, unsliced_ok=True)
        await self.db.commit()
        return {"project_id": made.id}

    async def becomes(self, out: dict, status: str) -> None:
        await self.db.execute(update(Project).where(Project.id == out["project_id"]).values(status=status))
        await self.db.commit()

    async def joins(self, name: str, *rights: str) -> None:
        """Somebody else takes from here on, with a folder of their own."""
        auth, _ = await _make_user(self.client, username=name, permissions=[*RIGHTS, "orders:read", *rights])
        self.client.headers.update(auth)
        await _connect(self.client, self.fake, self.fake.clock)


@pytest.fixture(autouse=True)
async def runtime(monkeypatch):
    set_language_cache("uk")
    monkeypatch.setattr(drukarmy_unpack, "runtime", drukarmy_unpack.UnpackRuntime())
    file_runtime.start()
    yield
    await file_runtime.stop()
    await drukarmy_unpack.runtime.stop()
    set_language_cache("en")


@pytest.fixture
async def depot(committing_client, db_session, takes, clock, monkeypatch, tmp_path):  # noqa: F811
    return await bench_of(Bench, committing_client, db_session, takes, clock, monkeypatch, tmp_path)


async def bench_of(kind, committing_client, db_session, takes, clock, monkeypatch, tmp_path):  # noqa: F811
    loads_after_the_answer(monkeypatch, committing_client)
    await _connect(committing_client, takes, clock)
    assert (await committing_client.get(f"{API}/account")).status_code == 200
    bench = kind(committing_client, db_session, takes)
    bench.folder = tmp_path
    return bench


# --- the order ----------------------------------------------------------------------------


async def test_the_order_has_the_parts_after_the_load(depot):
    out = await depot.taken(depot.ready(*FOUR, qty=2), depot.keeps("гак.stl", at=1))
    assert await depot.kit(out) == {"набір": 2, "гак": 1}
    assert await depot.entry(out) == {"at": V1, "is": "waits"}
    assert await depot.opens() == 1
    whole = {LID: 8, BODY: 2, "гак": 1}
    assert await depot.kit(out) == whole and await depot.parts() == whole  # and nothing stands for the file any more
    assert await depot.entry(out) == {"at": V1, "is": "parts"}
    assert await depot.journal(out) == [{"file": SET, "parts": [[LID, 8], [BODY, 2]]}]
    assert await depot.opens() == 0  # and it is done once
    assert await depot.kit(out) == whole and len(await depot.journal(out)) == 1


async def test_one_kind_stays_the_part_it_was(depot):
    out = await depot.taken(depot.ready([LID, LID], title="Верхня кришка"))
    (before,) = await depot.all(ProductPart)
    assert await depot.opens() == 1
    (after,) = await depot.all(ProductPart)
    assert (after.id, after.name) == (before.id, "Верхня кришка")
    assert await depot.kit(out) == {"Верхня кришка": 2}
    assert await depot.journal(out) == [{"file": SET, "parts": [["Верхня кришка", 2]]}]


async def test_an_order_of_a_variant(depot):
    out = await depot.taken(depot.ready(*FOUR), variant=SMALL)
    assert await depot.opens() == 1
    assert await depot.kit(out) == KIT


async def covered(depot, out: dict) -> int:
    """The units the order has ready: what PrintArmy hears is this."""
    (order,) = await grouped_figures(depot.db, project_ids=[out["project_id"]])
    await depot.db.commit()
    return order.lines[0].covered_units


async def printed(depot, out: dict, **pieces: int) -> None:
    row = PrintArchive(project_id=out["project_id"], filename="п.3mf", file_path="", file_size=0)
    row.project_line_id = (await depot.line(out)).id
    row.status, row.quantity, row.completed_at = "completed", 1, depot.fake.clock.now.replace(tzinfo=None)
    depot.db.add(row)
    await depot.db.flush()
    for key, quantity in pieces.items():
        depot.db.add(PrintArchivePart(archive_id=row.id, name=key, name_key=key, quantity=quantity))
    await depot.db.commit()


async def test_a_plate_of_it_is_a_kit(depot):
    """Before the parts are known nothing of the order is printed, whatever came off the printer."""
    out = await depot.taken(depot.ready(*FOUR))
    await printed(depot, out, кришка=4, корпус=1)
    assert await covered(depot, out) == 0
    await depot.opens()
    assert await covered(depot, out) == 1


async def test_a_model_beside_it_is_not_counted_twice(depot):
    out = await depot.taken(depot.keeps("Кришка.stl", qty=4), depot.ready(*FOUR, at=1))
    assert await depot.opens() == 1
    assert await depot.kit(out) == {"Кришка": 4, BODY: 1}


async def test_two_of_the_same_are_one_kit(depot):
    out = await depot.taken(depot.ready(*FOUR), depot.ready(*FOUR, name="набір mini.3mf", at=1))
    assert await depot.opens() == 2
    assert await depot.kit(out) == KIT == await depot.parts()


# --- when it is done ----------------------------------------------------------------------


async def test_a_restart_between_the_two(depot, monkeypatch):
    """What the file holds is kept with the file; the order is changed by whoever comes next, once."""
    out = await depot.taken(depot.ready(*FOUR))
    (row,) = await depot.all(DrukArmyProductFile)
    assert row.contents == {V1: [[LID, LID, 4], [BODY, BODY, 1]]}
    await depot.db.commit()

    async def cut_off(*_args, **_how):
        raise RuntimeError("the power went")

    with monkeypatch.context() as broken:
        broken.setattr(drukarmy_unpack.line_counts, "write", cut_off)
        assert await depot.opens() == 0
    assert await depot.kit(out) == await depot.parts() == {"набір": 1}  # the product and the order move together
    assert await depot.opens() == 1 and await depot.kit(out) == KIT


async def test_a_busy_product_waits_for_the_next_pass(depot, monkeypatch):
    out = await depot.taken(depot.ready(*FOUR))

    async def busy(*_args):
        raise product_gate.ProductBusy("project_lines")

    with monkeypatch.context() as taken:
        taken.setattr(drukarmy_unpack.drukarmy_catalog, "lock_configurations", busy)
        assert await depot.opens() == 0
    assert await depot.entry(out) == {"at": V1, "is": "waits"}
    assert await depot.opens() == 1 and await depot.kit(out) == KIT


async def test_it_comes_by_itself_after_the_load(depot, monkeypatch):
    passed = passes(monkeypatch)
    drukarmy_unpack.runtime.start()
    await asyncio.wait_for(passed.wait(), 20)
    loaded = asyncio.Event()
    monkeypatch.setattr(drukarmy_unpack.runtime, "wake", loaded.set)
    depot.shows(card(), depot.ready(*FOUR))
    out = await depot.take()
    loaded.clear()  # the order alone: its file is still to come
    await asyncio.wait_for(file_runtime.idle(), 20)
    assert loaded.is_set()
    passed.clear()
    drukarmy_unpack.runtime._woken.set()
    await asyncio.wait_for(passed.wait(), 20)
    assert await depot.kit(out) == KIT


# --- whose orders ---------------------------------------------------------------------------


async def test_two_orders_of_one_product_are_changed_together(depot):
    first, second = await depot.two()
    assert await depot.kit(first) == await depot.kit(second) == {"набір": 1}
    assert await depot.opens() == 1
    assert await depot.kit(first) == await depot.kit(second) == KIT == await depot.parts()
    assert [len(await depot.journal(out)) for out in (first, second)] == [1, 1]


async def test_two_takers_with_different_versions(depot):
    """Each order is of the version its taker has."""
    first = await depot.taken(depot.ready(*FOUR))
    await depot.joins("da_maker")
    second = await depot.taken(depot.ready([LID] * 6, ["шайба"], **NEWER), request=7)
    assert await depot.opens() == 2
    assert await depot.kit(first) == KIT and await depot.kit(second) == {LID: 6, "шайба": 1}
    assert (await depot.entry(first), await depot.entry(second)) == (
        {"at": V1, "is": "parts"},
        {"at": V2, "is": "parts"},
    )
    assert "набір" not in await depot.parts()


async def test_one_taker_not_loaded_yet_waits(depot):
    late, theirs = await depot.unloaded(), dict(depot.client.headers)
    await depot.joins("da_maker")
    out = await depot.taken(depot.ready(*FOUR), request=7)
    assert await depot.opens() == 1
    assert await depot.kit(out) == KIT and await depot.kit(late) == {"набір": 1}
    assert await depot.parts() == {"набір": 0, **KIT}
    depot.client.headers.update(theirs)
    assert (await depot.client.post(f"{API}/disconnect")).status_code == 200
    await _connect(depot.client, depot.fake, depot.fake.clock)
    await depot.loads(late)
    assert await depot.opens() == 1
    assert await depot.kit(late) == KIT == await depot.parts()  # nobody has the part for the file any more
    assert len(await depot.journal(late)) == 1


async def test_an_order_made_by_hand_follows_the_product(depot):
    out = await depot.taken(depot.ready(*FOUR, qty=2))
    same, other = await depot.by_hand(out), await depot.by_hand(out)
    await depot.edits(other, "набір", 3)
    await depot.opens()
    assert await depot.kit(same) == {LID: 8, BODY: 2}
    assert await depot.journal(same) == [{"file": SET, "parts": [[LID, 8], [BODY, 2]]}]
    assert await depot.kit(other) == {"набір": 3} and await depot.journal(other) == []
    assert (await depot.parts())["набір"] == 0  # it stays for that order


async def test_a_line_with_issued_units_keeps_the_part(depot):
    out = await depot.taken(depot.ready(*FOUR))
    line = await depot.line(out)
    line.assembled = 1
    await depot.db.commit()
    assert await depot.opens() == 1
    assert await depot.entry(out) == {"at": V1, "is": "moved"}
    assert await depot.kit(out) == {"набір": 1} and await depot.journal(out) == []
    assert await depot.parts() == {"набір": 0, **KIT}
    assert await depot.opens() == 0


async def test_a_completed_order_is_not_touched(depot):
    done, active = await depot.two()
    await depot.becomes(done, "completed")
    await depot.opens()
    assert await depot.kit(done) == {"набір": 1} and await depot.kit(active) == KIT
    assert await depot.entry(done) == {"at": V1, "is": "waits"}
    await depot.becomes(done, "active")  # reopened, it is one of them again
    assert await depot.opens() == 1 and await depot.kit(done) == KIT


async def test_a_line_that_cannot_change_now_holds_nobody(depot, monkeypatch):
    first, second = await depot.two()
    ask = order_recount.ensure_attribution_can_change

    async def corrected(db, project_id, *args, **how):
        if project_id == first["project_id"]:
            raise order_recount.HTTPException(409, "Reverse this product's recount corrections")
        await ask(db, project_id, *args, **how)

    with monkeypatch.context() as counted:
        counted.setattr(order_recount, "ensure_attribution_can_change", corrected)
        assert await depot.opens() == 1
    assert await depot.kit(first) == {"набір": 1} and await depot.kit(second) == KIT
    assert await depot.entry(first) == {"at": V1, "is": "held"}
    assert await depot.opens() == 1 and await depot.kit(first) == KIT
    assert await depot.entry(first) == {"at": V1, "is": "parts"}


# --- what a person changed ------------------------------------------------------------------


@pytest.mark.parametrize("what", ["the part", "its count in the order", "taken out of the order"])
async def test_a_changed_placeholder_or_count_is_left(depot, what):
    out = await depot.taken(depot.ready(*FOUR), depot.keeps("гак.stl", at=1))
    if what == "the part":
        await depot.db.execute(update(ProductPart).where(ProductPart.name == "набір").values(name="Моє", auto=False))
        await depot.db.commit()
    else:
        await depot.edits(out, "набір", 2 if what == "its count in the order" else 0)
    before = await depot.kit(out)
    await depot.opens()
    assert await depot.kit(out) == before and await depot.journal(out) == []
    assert await depot.entry(out) == {"at": V1, "is": "changed"}
    assert await depot.opens() == 0
    if what == "the part":
        assert await depot.parts() == {"Моє": 1, "гак": 1}


async def test_a_count_a_person_changed_moves_by_the_difference(depot):
    out = await depot.taken(depot.ready([LID, BODY]), depot.ready([LID, "гак"], name="ще.3mf", at=1))
    with_first = select(DrukArmyFileCopy).join(DrukArmyProductFile).where(DrukArmyProductFile.da_name == "ще.3mf")
    copy = await depot.db.scalar(with_first)
    copy.state = "failed"
    await depot.db.commit()
    assert await depot.opens() == 1
    await depot.edits(out, LID, 3)  # where the list needs one
    copy = await depot.db.scalar(with_first.execution_options(populate_existing=True))
    copy.state = "ready"
    await depot.db.commit()
    assert await depot.opens() == 1
    assert await depot.kit(out) == {LID: 4, BODY: 1, "гак": 1}
    assert (await depot.parts())[LID] == 2


async def test_the_notes_are_of_the_parts(depot):
    """What was said of the whole file is not true any more."""
    made = await depot.client.post("/api/v1/products/", json={"name": "Свій", "sku": "W02453"})
    product = made.json()["id"]
    for name in (LID, "прокладка"):
        depot.db.add(ProductPart(product_id=product, kind="printed", name=name, name_key=name, qty_per_unit=1))
    await depot.db.commit()
    out = await depot.taken(depot.ready(*FOUR))
    assert [note["code"] for note in (await depot.row(out)).notes] == ["product_joined", "part_new_zero"]
    await depot.opens()
    assert [(note["code"], note.get("file")) for note in (await depot.row(out)).notes] == [
        ("product_joined", None),
        ("part_new_zero", BODY),
        ("count_kept", LID),
        ("part_unlisted", "прокладка"),
    ]
    assert await depot.kit(out) == KIT


# --- what cannot be read ----------------------------------------------------------------------


async def test_no_plates_say_nothing(depot):
    out = await depot.taken(depot.unread())
    await depot.opens()
    assert await depot.entry(out) == {"at": V1, "is": "unread"} and await depot.kit(out) == {"набір": 1}
    assert await depot.opens() == 0

    # Another version comes, and that one says it.
    await depot.renews(out, depot.ready(*FOUR, **NEWER))
    assert await depot.opens() == 1
    assert await depot.entry(out) == {"at": V2, "is": "parts"} and await depot.kit(out) == KIT


async def test_a_file_without_a_link_waits(depot):
    out = await depot.taken(depot.ready(*FOUR, stl_file_url=None))
    assert await depot.opens() == 0
    assert (await depot.entry(out))["is"] == "waits" and await depot.kit(out) == {"набір": 1}


async def test_the_persons_own_file_in_its_place_changes_no_order(depot):
    """What stands in the library is not PrintArmy's any more, so it says nothing of the request."""
    out = await depot.taken(depot.ready(*FOUR))
    await depot.db.execute(update(DrukArmyProductFile).values(contents=None))
    await depot.db.execute(update(DrukArmyFileCopy).values(da_updated_at=None))
    await depot.db.commit()
    assert await depot.opens() == 0
    assert await depot.kit(out) == {"набір": 1} and (await depot.entry(out))["is"] == "waits"


async def before_the_update(depot) -> dict:
    """An order as the version before this one made it."""
    out = await depot.taken(depot.ready(*FOUR))
    await depot.db.execute(update(DrukArmyProductFile).values(contents=None))
    await depot.db.execute(update(DrukArmyTake).values(contents=None))
    await depot.db.commit()
    return out


async def test_files_loaded_before_the_update(depot):
    out = await before_the_update(depot)
    assert await depot.opens() == 1
    assert await depot.kit(out) == KIT == await depot.parts()
    assert await depot.entry(out) == {"at": V1, "is": "parts"}
    (row,) = await depot.all(DrukArmyProductFile)
    assert list(row.contents) == [V1]


async def test_a_missing_disk_is_not_unread(depot):
    out = await before_the_update(depot)
    (row,) = await depot.all(LibraryFile)
    path = to_absolute_path(row.file_path)
    await depot.db.commit()
    away = path.rename(path.with_suffix(".away"))
    assert await depot.opens() == 0
    assert await depot.entry(out) is None
    away.rename(path)
    assert await depot.opens() == 1 and await depot.kit(out) == KIT


# --- the runtime ----------------------------------------------------------------------------


def passes(monkeypatch) -> asyncio.Event:
    """Set when a pass has ended. Nothing else may be at the tests' only connection until then."""
    passed, once = asyncio.Event(), drukarmy_unpack.runtime.pass_once

    async def after():
        done = await once()
        passed.set()
        return done

    monkeypatch.setattr(drukarmy_unpack.runtime, "pass_once", after)
    return passed


async def test_a_restore_drains_it_and_a_held_sync_does_not_stop_it(depot, monkeypatch):
    """It asks PrintArmy nothing, so nothing has to be allowed after a restore."""
    depot.db.add(Settings(key=HELD, value="true"))
    out = await depot.taken(depot.ready(*FOUR))
    runtime, passed = drukarmy_unpack.runtime, passes(monkeypatch)
    going, done = asyncio.Event(), asyncio.Event()

    async def slow(due):
        going.set()
        await done.wait()
        return False

    with monkeypatch.context() as slowed:
        slowed.setattr(drukarmy_unpack, "_settle", slow)
        runtime.start()
        await going.wait()
        assert not await runtime.quiesce_for_restore(0.05)
        done.set()
        assert await runtime.quiesce_for_restore()
    runtime.wake()
    assert await depot.opens() == 0 and (await depot.entry(out))["is"] == "waits"  # its doors are closed
    await runtime.stop()
    passed.clear()
    runtime.start()
    await asyncio.wait_for(passed.wait(), 20)
    assert await depot.kit(out) == KIT


async def test_nobody_needs_a_token(depot):
    out = await depot.taken(depot.ready(*FOUR))
    assert (await depot.client.post(f"{API}/disconnect")).status_code == 200
    depot.fake.asked.clear()
    assert await depot.opens() == 1 and await depot.kit(out) == KIT
    assert depot.fake.asked == []
