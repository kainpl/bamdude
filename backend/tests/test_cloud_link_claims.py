"""What the portal is told about a printer's serial, and who has a place.

The portal counts places in the account's package by the serial of a printer. It is told a number only after
a person agreed, and only one the printer itself has answered under: a number typed by hand proves nothing.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from backend.app.models.cloud_link import CloudLinkPrinter
from backend.app.services.cloud_link import store
from backend.app.services.cloud_link.claims import collect


class Manager:
    """The printers that are on the line, by the serial their connection was made with."""

    def __init__(self, **clients: str):
        self.clients = {int(key[1:]): serial for key, serial in clients.items()}
        self.reports = 1
        self.connected = True

    def get_client(self, printer_id: int):
        serial = self.clients.get(printer_id)
        if serial is None:
            return None
        return SimpleNamespace(
            serial_number=serial,
            report_messages_since_connect=self.reports,
            state=SimpleNamespace(connected=self.connected),
        )


SILENT = Manager()


def on_the_line(*printers) -> Manager:
    return Manager(**{f"p{printer.id}": printer.serial_number for printer in printers})


def said(claims) -> list[tuple[str, str, str]]:
    return [(claim.id, claim.serial, claim.name) for claim in claims]


@pytest.fixture
async def opened(db_session, printer_factory):
    """Two printers opened from afar, and one that is not."""
    one, two, kept = [await printer_factory(name=f"P{number}", serial_number=f"01S00A{number}") for number in (1, 2, 3)]
    await store.set_publish_set(db_session, [one.id, two.id])
    return one, two, kept


async def test_a_printer_is_told_once_it_has_answered_under_its_number(db_session, opened):
    one, two, kept = opened
    assert await collect(db_session, SILENT) == []
    assert said(await collect(db_session, on_the_line(one, kept))) == [(str(one.id), "01S00A1", "P1")]
    # a start with nobody on the line yet: the proof is kept
    assert said(await collect(db_session, SILENT)) == [(str(one.id), "01S00A1", "P1")]
    assert len(await collect(db_session, on_the_line(one, two))) == 2


@pytest.mark.parametrize("silent", [{"reports": 0}, {"connected": False}])
async def test_a_connection_that_said_nothing_proves_nothing(db_session, opened, silent):
    manager = on_the_line(opened[0])
    for name, value in silent.items():
        setattr(manager, name, value)
    assert await collect(db_session, manager) == []


async def test_a_changed_number_is_proven_anew(db_session, opened):
    one, *_ = opened
    await collect(db_session, on_the_line(one))
    before = on_the_line(one)
    one.serial_number = "01S00A9"
    await db_session.commit()
    # the connection made with the old number still answers
    assert await collect(db_session, before) == []
    assert said(await collect(db_session, on_the_line(one))) == [(str(one.id), "01S00A9", "P1")]


async def test_an_archived_printer_is_taken_off_and_a_switched_off_one_is_not(db_session, opened):
    one, two, _ = opened
    await collect(db_session, on_the_line(one, two))
    one.archived = True
    two.is_active = False
    await db_session.commit()
    assert [claim.id for claim in await collect(db_session, SILENT)] == [str(two.id)]


async def test_saving_the_list_keeps_the_proof_of_those_that_stay(db_session, opened):
    one, two, kept = opened
    await collect(db_session, on_the_line(one, two))
    await store.set_publish_set(db_session, [two.id, kept.id])
    assert [claim.id for claim in await collect(db_session, SILENT)] == [str(two.id)]
    # taken off and opened again, it has to answer once more
    await store.set_publish_set(db_session, [one.id, two.id])
    assert [claim.id for claim in await collect(db_session, SILENT)] == [str(two.id)]


async def test_the_number_is_in_no_log(db_session, opened, caplog):
    with caplog.at_level(logging.DEBUG):
        assert await collect(db_session, on_the_line(opened[0]))
    # the database driver of the tests writes its every statement down at this level
    ours = [record.getMessage() for record in caplog.records if record.name.startswith("backend.")]
    assert not [line for line in ours if "01S00A1" in line]


# ------------------------------------------------------------ who has a place

PLACES = {"total": {"taken": 1, "of": 1}, "farm": {"taken": 1, "of": None}, "frees_at": None}


async def test_everything_opened_is_shown_until_the_portal_counts_places(db_session, opened):
    one, two, _ = opened
    assert await store.get_visible_set(db_session) == {one.id, two.id}
    await store.set_slots(db_session, {str(one.id): "ok", str(two.id): "no_slot"}, PLACES)
    assert await store.get_visible_set(db_session) == {one.id}
    config = await store.get_config(db_session)
    assert config.slots_at is not None
    assert config.places == PLACES
    # what a person opened is still what they opened
    assert await store.get_publish_set(db_session) == {one.id, two.id}

    await store.forget_slots(db_session)
    assert await store.get_visible_set(db_session) == {one.id, two.id}
    assert (await store.get_config(db_session)).places is None


async def test_only_ok_means_yes(db_session, opened):
    one, two, kept = opened
    long = "a_word_of_a_later_portal_that_is_longer_than_the_column"
    await store.set_slots(db_session, {str(one.id): long, str(kept.id): "ok", "not a number": "ok"}, PLACES)
    assert await store.get_visible_set(db_session) == set()
    rows = {row.printer_id: row.slot for row in (await db_session.scalars(store.select(CloudLinkPrinter))).all()}
    assert rows == {one.id: long[:32], two.id: None}


async def test_a_printer_taken_off_while_the_answer_is_written_down_is_no_error(db_session, test_engine, opened):
    one, two, _ = opened
    taken_off = []

    @event.listens_for(test_engine.sync_engine, "before_cursor_execute")
    def another_session_takes_it_off(_connection, cursor, statement, *_):
        if statement.startswith("UPDATE cloud_link_printers") and not taken_off:
            taken_off.append(two_id)
            cursor.execute(f"DELETE FROM cloud_link_printers WHERE printer_id = {two_id}")

    two_id = two.id
    await store.set_slots(db_session, {str(one.id): "ok", str(two.id): "ok"}, PLACES)
    assert taken_off
    assert await store.get_visible_set(db_session) == {one.id}


async def test_the_answer_says_all_of_it_each_time(db_session, opened):
    one, two, _ = opened
    await store.set_slots(db_session, {str(one.id): "ok", str(two.id): "ok"}, PLACES)
    await store.set_slots(db_session, {str(two.id): "ok"}, PLACES)
    assert await store.get_visible_set(db_session) == {two.id}


async def test_a_person_agrees_once_and_a_new_pairing_starts_afresh(db_session, opened):
    one, *_ = opened
    assert (await store.get_config(db_session)).serials_agreed_at is None
    first = (await store.agree_serials(db_session)).serials_agreed_at
    assert first is not None
    assert (await store.agree_serials(db_session)).serials_agreed_at == first

    await store.set_slots(db_session, {str(one.id): "no_slot"}, PLACES)
    row = await store.clear_credentials(db_session)
    assert (row.serials_agreed_at, row.slots_at, row.places) == (None, None, None)
    assert one.id in await store.get_visible_set(db_session)


async def test_a_new_pairing_does_not_go_by_the_answer_to_the_old_one(db_session, opened):
    """A revoked farm is paired again without unpairing, and maybe with another account."""
    one, two, _ = opened
    count = {"taken": 0, "of": 0}
    await store.set_slots(db_session, {str(one.id): "ok"}, {"total": count, "farm": count, "frees_at": None})
    await store.save_credentials(db_session, "inst_2", "s3cr3t")
    assert await store.get_visible_set(db_session) == {one.id, two.id}
