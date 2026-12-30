"""When a channel's failure is told, and when it is over (spec notification-channel-failure, «Бот Telegram»,
«Коли сказати»)."""

from datetime import datetime, timedelta

from backend.app.services.channel_failures import Failure, step

T0 = datetime(2026, 12, 29, 2, 10)


def at(minutes=0, **more):
    return T0 + timedelta(minutes=minutes, **more)


def lost(since=0, *, last=None, kind="delivery", ended=None, told=None, reason="no connection"):
    """A failure that cost a message; the times are minutes from T0."""
    return Failure(
        since=at(since),
        last_at=at(since if last is None else last),
        ended_at=None if ended is None else at(ended),
        kind=kind,
        reason=reason,
        notified_at=None if told is None else at(told),
    )


class TestWhenItIsTold:
    def test_nothing_wrong_nothing_told(self):
        assert step(Failure(), now=at()) == (Failure(), None)
        assert step(Failure(notified_at=at(-60)), now=at(), bot="running") == (Failure(notified_at=at(-60)), None)

    def test_a_new_failure_is_told_once(self):
        told, tell = step(lost(), now=at(1))
        assert (tell, told.notified_at) == ("failed", at(1))
        assert step(told, now=at(2)) == (told, None)
        # Forty more messages later, seven hours in: still one notice.
        later = lost(last=420, told=1)
        assert step(later, now=at(421)) == (later, None)

    def test_a_failure_written_while_the_review_was_starting_is_told_once(self):
        told, tell = step(lost(since=1), now=at(0))
        assert tell == "failed"
        assert step(told, now=at(2))[1] is None

    def test_a_new_failure_within_six_hours_waits_for_them(self):
        waiting = lost(since=100, told=0)
        assert step(waiting, now=at(101)) == (waiting, None)
        assert step(waiting, now=at(359)) == (waiting, None)
        assert step(waiting, now=at(360))[1] == "failed"

    def test_a_failure_that_came_and_went_within_six_hours_is_not_told(self):
        assert step(lost(since=100, ended=130, told=0), now=at(131)) == (Failure(notified_at=at(0)), None)

    def test_a_failure_over_before_the_review_is_still_told(self):
        state, tell = step(lost(ended=0), now=at(1))
        assert (state, tell) == (Failure(notified_at=at(1)), "failed_and_over")

    def test_its_end_is_told_when_it_was(self):
        assert step(lost(ended=170, told=1), now=at(171)) == (Failure(notified_at=at(1)), "recovered")

    def test_a_channel_switched_off_says_nothing(self):
        assert step(lost(), now=at(1), enabled=False) == (Failure(), None)
        assert step(Failure(), now=at(1), enabled=False, bot="refused") == (Failure(), None)


class TestTheIntegration:
    """A channel that sends through an integration with a switch of its own in Settings (Home Assistant)."""

    def test_off_is_told_once_without_a_lost_message(self):
        state, tell = step(Failure(), now=at(), integration_on=False)
        assert (tell, state.kind, state.since, state.last_at) == ("failed", "integration_off", at(), None)
        assert step(state, now=at(900), integration_on=False) == (state, None)

    def test_off_takes_the_place_of_what_failed_before(self):
        state, tell = step(lost(told=0), now=at(400), integration_on=False)
        assert (tell, state.kind, state.since, state.last_at, state.reason) == (
            "failed",
            "integration_off",
            at(400),
            None,
            None,
        )

    def test_on_ends_only_that(self):
        off = Failure(since=at(), kind="integration_off", notified_at=at())
        assert step(off, now=at(9), integration_on=True) == (Failure(notified_at=at()), "recovered")
        delivery = lost(told=1)
        assert step(delivery, now=at(9), integration_on=True) == (delivery, None)
        assert step(Failure(), now=at(9), integration_on=True) == (Failure(), None)

    def test_a_channel_switched_off_itself_says_nothing(self):
        assert step(Failure(), now=at(), enabled=False, integration_on=False) == (Failure(), None)


class TestTheBot:
    def test_unknown_changes_nothing(self):
        told = lost(told=1)
        assert step(told, now=at(10), bot=None) == (told, None)

    def test_a_refused_token_is_told_at_once(self):
        state, tell = step(Failure(), now=at(), bot="refused")
        assert tell == "failed"
        assert (state.kind, state.since, state.last_at, state.reason) == ("bot_refused", at(), None, None)
        assert step(state, now=at(1), bot="refused") == (state, None)

    def test_a_silent_bot_is_a_failure_of_its_own(self):
        state, tell = step(Failure(), now=at(), bot="silent")
        assert (tell, state.kind, state.last_at) == ("failed", "bot_silent", None)

    def test_a_silent_bot_joins_the_lost_messages(self):
        state, tell = step(lost(told=1), now=at(6), bot="silent")
        assert tell is None
        assert state == lost(told=1, kind="bot_silent")

    def test_a_silent_bot_after_a_message_that_came_through_loses_the_message_line(self):
        state, tell = step(lost(ended=5, told=1), now=at(6), bot="silent")
        assert tell is None
        assert (state.kind, state.ended_at, state.last_at, state.reason) == ("bot_silent", None, None, None)

    def test_a_refused_token_after_an_outage_is_its_own_failure(self):
        state, tell = step(lost(told=1, kind="bot_silent"), now=at(60), bot="refused")
        assert (state.kind, state.since, state.last_at, tell) == ("bot_refused", at(60), at(0), None)
        assert step(state, now=at(361), bot="refused")[1] == "failed"

    def test_a_refused_token_stays_the_cause_through_an_outage(self):
        refused = Failure(since=at(), kind="bot_refused", notified_at=at())
        assert step(refused, now=at(30), bot="silent") == (refused, None)
        assert step(refused, now=at(400), bot="refused") == (refused, None)

    def test_the_working_bot_ends_it(self):
        assert step(lost(last=5, told=1), now=at(8), bot="running") == (Failure(notified_at=at(1)), "recovered")
        silent = Failure(since=at(), kind="bot_silent", notified_at=at())
        assert step(silent, now=at(1), bot="running") == (Failure(notified_at=at()), "recovered")

    def test_a_message_just_lost_is_believed_over_the_bot(self):
        # "Running" is what the last long poll said, up to 70 seconds ago.
        fresh = lost(last=5, told=1)
        assert step(fresh, now=at(6), bot="running") == (fresh, None)
        assert step(lost(), now=at(1), bot="running")[1] == "failed"

    def test_a_token_another_program_uses_ends_the_bots_failure_only(self):
        silent = Failure(since=at(), kind="bot_silent", notified_at=at())
        assert step(silent, now=at(9), bot="conflict") == (Failure(notified_at=at()), "recovered")
        delivery = lost(told=1)
        assert step(delivery, now=at(9), bot="conflict") == (delivery, None)
        assert step(Failure(), now=at(9), bot="conflict") == (Failure(), None)
