"""The queue's «To do» list (upstream #3615, G02 N15): the pure list and the schedulers' structured holds.

The list is built from facts, never from the waiting text: the printer-queue scheduler keeps a hold only beside
the code and text it wrote, the AutoQueue scheduler only beside the row revision it judged.
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.services.auto_queue_eligibility import router_row_revision
from backend.app.services.auto_queue_scheduler import AutoQueueScheduler
from backend.app.services.filament_deficit import SlotShortfall
from backend.app.services.print_scheduler import PrintScheduler, _PowerOnWake, _short_spool_filaments
from backend.app.services.queue_todo import (
    AUTO_QUEUE,
    PRINTER_QUEUE,
    FilamentHold,
    PausedForFilament,
    ShortTray,
    TodoFilament,
    TodoJob,
    build_todo,
    filament_from_facts,
    normalize_hex,
)

RED = TodoFilament("PLA", "#FF0000", "Red")
BLUE = TodoFilament("PETG", "#0000FF")


def pinned(job_id, printer_id, *, name=None, staged=False, can_start=False):
    return TodoJob(
        queue=PRINTER_QUEUE,
        id=job_id,
        name=name or f"Row {job_id}",
        printer_ids=frozenset({printer_id}),
        pinned_id=printer_id,
        model_key=None,
        model_label=None,
        location_id=None,
        location_label=None,
        manual_start=staged,
        can_start=can_start,
    )


def auto(job_id, printer_ids, *, model="X1C", location=None, staged=False, can_start=False):
    return TodoJob(
        queue=AUTO_QUEUE,
        id=job_id,
        name=f"Auto {job_id}",
        printer_ids=frozenset(printer_ids),
        pinned_id=None,
        model_key=model.casefold(),
        model_label=model,
        location_id=location[0] if location else None,
        location_label=location[1] if location else None,
        manual_start=staged,
        can_start=can_start,
    )


def kinds(group):
    return [entry["kind"] for entry in group["entries"]]


def job_ids(entry):
    return [(job["queue"], job["id"]) for job in entry["jobs"]]


class TestFacts:
    def test_a_refusal_s_facts_name_the_filament(self):
        assert filament_from_facts({"wanted": "PLA", "colour": "Red", "colour_hex": "ff0000ff"}) == RED
        # Neither a saved nor a catalogue name: the colour is the hex, and no name is shown twice.
        assert filament_from_facts({"wanted": "PETG", "colour": "#0000ff"}) == BLUE
        assert filament_from_facts({"wanted": "ABS"}) == TodoFilament("ABS", "")
        assert filament_from_facts({"wanted": "PLA", "none_left": True}).no_stock is True
        assert filament_from_facts({"slot": 1}) is None

    def test_a_colour_the_catalogue_named_keeps_its_hex(self):
        # ``ColourNames.named`` puts the name in place of the hex and drops ``colour_hex``.
        raw = {"wanted": "PLA", "colour": "#FF0000", "colour_hex": "FF0000"}
        assert filament_from_facts({"wanted": "PLA", "colour": "Red"}, raw) == RED
        # A name the job saved comes with no hex at all: the name alone.
        assert filament_from_facts({"wanted": "PLA", "colour": "Red"}, {"wanted": "PLA", "colour": "Red"}) == (
            TodoFilament("PLA", "", "Red")
        )
        assert filament_from_facts({"wanted": "  "}) is None

    @pytest.mark.parametrize(
        ("raw", "hex_colour"),
        [("ff0000", "#FF0000"), ("#00ff00ff", "#00FF00"), (" 0000FF ", "#0000FF"), ("red", ""), (None, ""), (12, "")],
    )
    def test_normalize_hex(self, raw, hex_colour):
        assert normalize_hex(raw) == hex_colour


class TestBuildTodo:
    def test_a_printer_state_lists_every_job_that_could_go_there(self):
        jobs = [pinned(1, 7), auto(1, {7, 8}), pinned(2, 8)]
        todo = build_todo(jobs, {7: "A", 8: "B"}, {}, [7], {}, [])

        (group,) = todo["groups"]
        assert (group["printer_id"], group["printer_name"], kinds(group)) == (7, "A", ["plate_clear"])
        # Two tables, two id sequences: a printer row and an AutoQueue job with the same number are two jobs.
        assert job_ids(group["entries"][0]) == [("printer", 1), ("auto", 1)]
        assert todo["count"] == 1

    def test_a_printer_with_no_waiting_job_or_out_of_sight_has_no_group(self):
        jobs = [pinned(1, 7)]
        assert build_todo(jobs, {7: "A", 8: "B"}, {}, [8], {8: "Door"}, [8])["groups"] == []
        # Printer 9 is not visible to the caller: its state is not listed, nor its rows.
        assert build_todo([pinned(2, 9)], {7: "A"}, {}, [9], {}, [])["count"] == 0

    def test_entries_follow_the_kind_order_and_groups_the_queue_order(self):
        jobs = [pinned(1, 8, staged=True), pinned(2, 7)]
        holds = {("printer", 2): [FilamentHold(7, (RED,))]}
        todo = build_todo(jobs, {7: "A", 8: "B"}, holds, [7], {7: "Door"}, [7], {7: 6})

        assert [g["printer_name"] for g in todo["groups"]] == ["B", "A"]
        assert kinds(todo["groups"][1]) == [
            "plate_clear",
            "plate_changer_empty",
            "sensor_interlock",
            "power_on_failed",
            "load_filament",
        ]
        entries = {e["kind"]: e for e in todo["groups"][1]["entries"]}
        assert entries["sensor_interlock"]["detail"] == "Door"
        assert entries["plate_changer_empty"]["plate_capacity"] == 6
        assert todo["count"] == 6

    def test_jobs_waiting_for_the_same_filament_share_an_entry(self):
        jobs = [pinned(1, 7), pinned(2, 7), pinned(3, 7)]
        holds = {
            ("printer", 1): [FilamentHold(7, (RED,))],
            ("printer", 2): [FilamentHold(7, (RED,))],
            ("printer", 3): [FilamentHold(7, (BLUE,))],
        }
        (group,) = build_todo(jobs, {7: "A"}, holds, [], {}, [])["groups"]

        assert [job_ids(e) for e in group["entries"]] == [[("printer", 1), ("printer", 2)], [("printer", 3)]]
        assert group["entries"][0]["filaments"][0] == {
            "type": "PLA",
            "color": "#FF0000",
            "color_name": "Red",
            "no_stock": False,
            "short": False,
            "short_trays": [],
            "slots": "",
            "required_grams": None,
        }

    def test_a_short_spool_and_a_missing_one_are_two_things_to_do(self):
        short = TodoFilament("PLA", "#FF0000", short=True, short_trays=(ShortTray("A1", 12.0),), required_grams=30)
        jobs = [pinned(1, 7), pinned(2, 7)]
        holds = {
            ("printer", 1): [FilamentHold(7, (short,))],
            ("printer", 2): [FilamentHold(7, (TodoFilament("PLA", "#FF0000"),))],
        }
        (group,) = build_todo(jobs, {7: "A"}, holds, [], {}, [])["groups"]
        assert [e["filaments"][0]["short"] for e in group["entries"]] == [True, False]
        assert group["entries"][0]["filaments"][0]["short_trays"] == [{"slot": "A1", "remaining_grams": 12.0}]

    def test_jobs_short_on_one_spool_name_the_most_any_of_them_needs(self):
        def short(grams):
            return TodoFilament("PLA", "", short=True, short_trays=(ShortTray("A1", 5.0),), required_grams=grams)

        jobs = [pinned(1, 7), pinned(2, 7)]
        holds = {("printer", 1): [FilamentHold(7, (short(20),))], ("printer", 2): [FilamentHold(7, (short(45),))]}
        (group,) = build_todo(jobs, {7: "A"}, holds, [], {}, [])["groups"]
        (entry,) = group["entries"]
        assert entry["filaments"][0]["required_grams"] == 45
        assert len(entry["jobs"]) == 2

    def test_an_autoqueue_job_names_the_printers_that_miss_the_fewest_filaments(self):
        jobs = [auto(4, {7, 8, 9}, location=(3, "Hall"))]
        holds = {
            ("auto", 4): [
                FilamentHold(7, (RED,)),
                FilamentHold(8, (RED,)),
                FilamentHold(9, (RED, BLUE)),
                FilamentHold(99, (BLUE,)),  # out of sight: never named, never counted
            ]
        }
        todo = build_todo(jobs, {7: "A", 8: "B", 9: "C"}, holds, [], {}, [])

        (group,) = todo["groups"]
        assert (group["printer_id"], group["target_model"], group["target_location"]) == (None, "X1C", "Hall")
        (entry,) = group["entries"]
        assert entry["printers"] == [{"id": 7, "name": "A"}, {"id": 8, "name": "B"}]
        assert [f["type"] for f in entry["filaments"]] == ["PLA"]

    def test_a_short_tray_is_named_for_one_printer_only(self):
        def short(slot):
            return TodoFilament("PLA", "", short=True, short_trays=(ShortTray(slot, 3.0),), required_grams=9)

        one = build_todo([auto(4, {7})], {7: "A", 8: "B"}, {("auto", 4): [FilamentHold(7, (short("A1"),))]}, [], {}, [])
        assert one["groups"][0]["entries"][0]["filaments"][0]["short_trays"] == [{"slot": "A1", "remaining_grams": 3.0}]
        two = build_todo(
            [auto(4, {7, 8})],
            {7: "A", 8: "B"},
            {("auto", 4): [FilamentHold(7, (short("A1"),)), FilamentHold(8, (short("B3"),))]},
            [],
            {},
            [],
        )
        (entry,) = two["groups"][0]["entries"]
        assert entry["filaments"][0]["short_trays"] == [] and len(entry["printers"]) == 2

    def test_a_farm_wide_hold_names_no_printer(self):
        todo = build_todo([auto(4, set())], {7: "A"}, {("auto", 4): [FilamentHold(None, (RED,))]}, [], {}, [])
        (entry,) = todo["groups"][0]["entries"]
        assert entry["kind"] == "load_filament" and entry["printers"] == []

    def test_autoqueue_jobs_of_one_model_and_location_share_a_group(self):
        jobs = [
            auto(1, set(), staged=True),
            auto(2, set(), staged=True, location=(3, "Hall")),
            auto(3, set(), staged=True),
        ]
        todo = build_todo(jobs, {}, {}, [], {}, [])
        assert [(g["target_model"], g["target_location"], len(g["entries"][0]["jobs"])) for g in todo["groups"]] == [
            ("X1C", None, 2),
            ("X1C", "Hall", 1),
        ]

    def test_only_a_staged_entry_carries_the_start_right(self):
        jobs = [pinned(1, 7, staged=True, can_start=True), pinned(2, 7, staged=True)]
        (group,) = build_todo(jobs, {7: "A"}, {}, [7], {}, [])["groups"]
        entries = {e["kind"]: e for e in group["entries"]}
        assert [j["can_start"] for j in entries["start_staged"]["jobs"]] == [True, False]
        assert [j["can_start"] for j in entries["plate_clear"]["jobs"]] == [False, False]


def _row(item_id=11, queue_id=7, code=None, reason=None):
    return SimpleNamespace(id=item_id, queue_id=queue_id, waiting_reason_code=code, waiting_reason=reason)


class TestPrinterQueueHolds:
    async def _wait(self, scheduler, row, code, message, *, holds=True):
        db = AsyncMock()
        with patch("backend.app.services.print_scheduler.write_wait_reason", AsyncMock(return_value=holds)):
            result = await scheduler._wait(db, row, code, message)
        if holds:
            row.waiting_reason_code, row.waiting_reason = code, message
        return result

    async def test_a_written_filament_wait_keeps_its_draft(self):
        scheduler = PrintScheduler()
        row = _row()
        scheduler._todo_draft[row.id] = (RED,)
        await self._wait(scheduler, row, "filament_unavailable", "Waiting for PLA Red")

        assert scheduler.todo_holds(row) == [FilamentHold(7, (RED,))]
        assert scheduler._todo_draft == {}

    async def test_the_hold_follows_the_row_s_own_words(self):
        scheduler = PrintScheduler()
        row = _row()
        scheduler._todo_draft[row.id] = (RED,)
        await self._wait(scheduler, row, "filament_unavailable", "Waiting for PLA Red")

        # Another writer changed the row's text, or its code: the list names nothing until the next pass.
        row.waiting_reason = "Paused by an operator"
        assert scheduler.todo_holds(row) == []
        row.waiting_reason, row.waiting_reason_code = "Waiting for PLA Red", "queue_paused"
        assert scheduler.todo_holds(row) == []

    async def test_another_wait_ends_the_hold(self):
        scheduler = PrintScheduler()
        row = _row()
        scheduler._todo_draft[row.id] = (RED,)
        await self._wait(scheduler, row, "filament_unavailable", "Waiting for PLA Red")
        # No draft this time: a wait that names no filament.
        await self._wait(scheduler, row, "printer_busy", "Printer is busy")
        assert scheduler._todo_holds == {}

    async def test_a_draft_under_another_code_or_an_unwritten_wait_is_not_kept(self):
        scheduler = PrintScheduler()
        row = _row()
        scheduler._todo_draft[row.id] = (RED,)
        await self._wait(scheduler, row, "printer_busy", "Printer is busy")
        assert scheduler._todo_holds == {} and scheduler._todo_draft == {}

        scheduler._todo_holds[row.id] = ("filament_unavailable", "old", (RED,))
        scheduler._todo_draft[row.id] = (BLUE,)
        await self._wait(scheduler, row, "filament_unavailable", "Waiting for PETG", holds=False)
        assert scheduler._todo_holds == {}

    def test_short_spools_are_named_by_their_tray(self):
        loaded = [
            {"global_tray_id": 1, "type": "PLA ", "color": "FF0000FF"},
            {"global_tray_id": 254, "type": "PETG", "color": "00FF00"},
        ]
        shortfalls = [SlotShortfall("A2", 1, 30.0, 12.5), SlotShortfall("Ext", 254, 8.0, 2.0)]

        first, second = _short_spool_filaments(shortfalls, loaded)

        assert (first.type, first.color, first.short, first.required_grams) == ("PLA", "#FF0000", True, 30.0)
        assert first.short_trays == (ShortTray("A2", 12.5),)
        assert second.short_trays == (ShortTray("Ext", 2.0),)

    def test_power_on_failed_is_the_cool_off_of_a_printer_still_offline(self):
        scheduler = PrintScheduler()
        now = time.monotonic()
        scheduler._power_on_wakes = {
            1: _PowerOnWake(primary_plug_id=1, grace_until=now - 5, cooloff_until=now + 100),
            2: _PowerOnWake(primary_plug_id=2, grace_until=now + 100, cooloff_until=now + 200),  # still booting
            3: _PowerOnWake(primary_plug_id=3, grace_until=now - 50, cooloff_until=now - 1),  # cool-off over
            4: _PowerOnWake(primary_plug_id=4, grace_until=now - 5, cooloff_until=now + 100),
        }
        with patch(
            "backend.app.services.print_scheduler.printer_manager.is_connected",
            MagicMock(side_effect=lambda pid: pid == 4),
        ):
            assert scheduler.power_on_failed_printers() == {1}
        # Read only: the records stay for the pass that owns them.
        assert set(scheduler._power_on_wakes) == {1, 2, 3, 4}


class TestAutoQueueHolds:
    def test_a_hold_stands_while_the_row_is_the_revision_judged(self):
        scheduler = AutoQueueScheduler()
        item = AutoQueueItem(id=5, status="pending", target_model="X1C", position=1)
        holds = (FilamentHold(7, (RED,)),)
        scheduler._todo_holds[item.id] = (router_row_revision(item), holds)

        assert scheduler.todo_holds(item) == [FilamentHold(7, (RED,))]
        item.target_model = "P1S"
        assert scheduler.todo_holds(item) == []

    def test_stop_forgets_the_holds(self):
        scheduler = AutoQueueScheduler()
        item = AutoQueueItem(id=5, status="pending", target_model="X1C", position=1)
        scheduler._todo_holds[item.id] = (router_row_revision(item), (FilamentHold(7, (RED,)),))
        scheduler.stop()
        assert scheduler.todo_holds(item) == []


class TestAPrintPausedForFilament:
    def test_it_is_listed_first_with_its_own_print(self):
        paused = {2: PausedForFilament(pinned(9, 2, name="Stopped"), "AMS A Slot 3 filament has run out.", (RED,))}
        todo = build_todo(
            [pinned(1, 1), pinned(2, 2)], {1: "A", 2: "B"}, {}, [1, 2], {}, [], paused_for_filament=paused
        )

        assert [g["printer_name"] for g in todo["groups"]] == ["B", "A"]
        assert kinds(todo["groups"][0]) == ["filament_runout", "plate_clear"]
        entry = todo["groups"][0]["entries"][0]
        assert job_ids(entry) == [(PRINTER_QUEUE, 9)]
        assert entry["detail"] == "AMS A Slot 3 filament has run out."
        assert [(f["type"], f["color"]) for f in entry["filaments"]] == [("PLA", "#FF0000")]
        assert todo["count"] == 3

    def test_with_nothing_waiting_it_is_still_listed(self):
        todo = build_todo([], {1: "A"}, {}, [], {}, [], paused_for_filament={1: PausedForFilament()})

        (entry,) = todo["groups"][0]["entries"]
        assert (entry["kind"], entry["jobs"], entry["filaments"], todo["count"]) == ("filament_runout", [], [], 1)

    def test_without_a_row_it_names_the_jobs_behind_it(self):
        todo = build_todo(
            [pinned(1, 1), pinned(2, 2), auto(3, {1, 2})],
            {1: "A", 2: "B"}, {}, [], {}, [], paused_for_filament={1: PausedForFilament()},
        )  # fmt: skip

        assert job_ids(todo["groups"][0]["entries"][0]) == [(PRINTER_QUEUE, 1), (AUTO_QUEUE, 3)]

    def test_a_printer_the_reader_does_not_see_is_not_named(self):
        assert build_todo([], {1: "A"}, {}, [], {}, [], paused_for_filament={7: PausedForFilament()})["groups"] == []
