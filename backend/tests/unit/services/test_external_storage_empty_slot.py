"""The "store on external storage" check reads the slot, not just the toggle.

Ported from upstream `fffa68ec` (#2780). The toggle says where the printer
*would* put a sent file; an empty slot says it cannot. Reading only the toggle
passed a printer that had nowhere to write, leaving the operator with archive
cards that never filled and a diagnostic insisting everything was fine.

⚠️ The interesting part is what it must NOT do. ``sdcard_state`` defaults to 0,
and 0 is also NO_SDCARD — so "the printer says there is no card" and "the
printer has not said anything yet" are the same value. Acting on that without
evidence turns every printer that has not published its storage into a fault.
"""

from __future__ import annotations

from types import SimpleNamespace

from backend.app.services.printer_diagnostic import _external_storage_check


def _state(**kw):
    base = {
        "connected": True,
        "store_to_sdcard": True,
        "sdcard_state": 1,
        "sdcard_state_seen": True,
        "print_option_support": None,
    }
    base.update(kw)
    return SimpleNamespace(**base)


def _printer(model="X1C"):
    return SimpleNamespace(model=model)


def _status(state, printer=None):
    return _external_storage_check(state, printer or _printer()).status


def _params(state, printer=None):
    return _external_storage_check(state, printer or _printer()).params or {}


class TestTheSlotIsPartOfTheAnswer:
    def test_toggle_on_with_a_healthy_card_passes(self):
        assert _status(_state()) == "pass"

    def test_toggle_on_with_an_empty_slot_fails(self):
        assert _status(_state(sdcard_state=0)) == "fail"

    def test_and_says_why(self):
        assert _params(_state(sdcard_state=0)).get("reason") == "no_card"


class TestSilenceIsNotEvidence:
    def test_an_unreported_slot_does_not_fail(self):
        """The default is 0, which is also NO_SDCARD. A printer that has not
        published its storage yet must not read as a printer with no card."""
        assert _status(_state(sdcard_state=0, sdcard_state_seen=False)) == "pass"

    def test_a_state_missing_the_flag_entirely_does_not_fail(self):
        bare = SimpleNamespace(connected=True, store_to_sdcard=True, print_option_support=None)

        assert _external_storage_check(bare, _printer()).status == "pass"


class TestItStillDefersWhereItShould:
    def test_a_disconnected_printer_is_skipped(self):
        assert _status(_state(connected=False, sdcard_state=0)) == "skip"

    def test_a_model_with_no_slot_is_skipped(self):
        assert _status(_state(sdcard_state=0), _printer(model="A1 mini")) == "skip"

    def test_the_toggle_being_off_is_still_its_own_failure(self):
        """Unchanged behaviour — and the branch that answers for a P1, where the
        toggle cannot be switched on at all, so the empty-slot message can never
        promise a fix that inserting a card does not deliver."""
        assert _status(_state(store_to_sdcard=False)) == "fail"


class TestAPrinterThatPrintsFromInternalStorage:
    """An empty slot is no fault where the print goes to internal storage: "insert a card" was wrong advice."""

    @staticmethod
    def _internal(**kw):
        return _state(sdcard_state=0, print_option_support={"print_with_emmc": True}, **kw)

    def test_whichever_way_the_option_is_set(self):
        for toggle in (True, False, None):
            state = self._internal(store_to_sdcard=toggle)
            assert _status(state, _printer("X2D")) == "skip"
            assert _params(state, _printer("X2D")) == {"reason": "internal_storage"}

    def test_a_printer_that_may_not_print_without_a_card_still_fails(self):
        refused = _state(sdcard_state=0, print_option_support={"print_with_emmc": False})
        assert _status(refused, _printer("X2D")) == "fail"
        assert _params(refused, _printer("X2D")) == {"reason": "no_card"}

    def test_a_card_in_the_slot_is_judged_by_the_option_as_before(self):
        carded = _state(store_to_sdcard=False, print_option_support={"print_with_emmc": True})
        assert _params(carded, _printer("X2D")) != {"reason": "internal_storage"}

    def test_silence_is_not_an_empty_slot(self):
        assert _status(self._internal(sdcard_state_seen=False), _printer("X2D")) == "pass"
