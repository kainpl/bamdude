"""The queue timeline's forecast — the router replayed with every start recorded (owner, 2026-12-07).

Pure: a farm view by hand, every number worked out by hand. Unless a test says so there is no
preparation, no plate service and no stagger, so a print on a printer free at t ends at t + its
seconds.
"""

from backend.app.services.queue_rebalance import FarmView, Fit, Machine, MovableItem
from backend.app.services.queue_timeline import _deal
from backend.app.services.rebalance_replay import Held, Job, Lane, Span, replay

YES = Fit("yes")
NO = Fit("no")


class _Fits:
    def __init__(self, home=None):
        self._home = home or {}  # (item_id, printer_id) → Fit

    def home(self, item_id, printer_id):
        return self._home.get((item_id, printer_id), YES)

    def target(self, item_id, plate, printer_id, *, companion=False):
        return YES

    def target_prep(self, item_id, plate):
        return None


def _item(item_id, seconds=3600, position=0, model="p1s"):
    return MovableItem(
        item_id=item_id, line_id=None, home_model=model, yield_parts=0, seconds=seconds, position=position, group="P1S"
    )


def _farm(machines, tail=(), fits=None):
    return FarmView(machines={m.printer_id: m for m in machines}, fits=fits or _Fits(), tail=tuple(tail))


def test_the_replay_records_every_start_with_its_row():
    lanes = [
        Lane(1, held=(Held(600.0, started=True), Held(1000.0, ref=41), Held(None, ref=42), Held(50.0, ref=43))),
        Lane(2, ready=True),
    ]
    jobs = [Job(job_id=7, position=1, group="P1S", seconds=300.0, fits=((2, True, 0),))]
    result = replay(lanes, jobs, record=True)
    assert result.spans == [
        Span(1, 0.0, 0.0, 600.0, started=True),
        Span(2, 0.0, 0.0, 300.0, job=7),
        Span(1, 600.0, 600.0, 1600.0, ref=41),
        # No estimate: the bar is open, and nothing after it starts (row 43 is never drawn).
        Span(1, 1600.0, 1600.0, None, ref=42),
    ]


def test_a_replay_without_record_keeps_nothing():
    result = replay([Lane(1, held=(Held(600.0, ref=41),))], [])
    assert result.spans == []


def test_the_horizon_stops_the_replay():
    lane = Lane(1, held=tuple(Held(1000.0, ref=i) for i in (1, 2, 3)))
    result = replay([lane], [], record=True, horizon=1500.0)
    assert [span.ref for span in result.spans] == [1, 2]
    assert result.cut


def test_the_timeline_deals_the_auto_queue_as_the_router_does():
    """Printer 1 prints its own row first; printer 2 is free: job 10 (position 1) goes there now,
    job 11 waits for the first printer to free — printer 1 at 3600, before printer 2 at 7200."""
    machines = [
        Machine(1, "p1s", ready=False, held=(Held(3600.0, ref=5),)),
        Machine(2, "p1s", ready=True, held=()),
    ]
    timeline = _deal(_farm(machines, [_item(10, 7200, 1), _item(11, 1800, 2)]), horizon=24 * 3600)
    bars = {(bar.queue_item_id, bar.auto_item_id): bar for bar in timeline.bars}
    assert (bars[(5, None)].printer_id, bars[(5, None)].start, bars[(5, None)].finish) == (1, 0.0, 3600.0)
    assert (bars[(None, 10)].printer_id, bars[(None, 10)].finish) == (2, 7200.0)
    assert (bars[(None, 11)].printer_id, bars[(None, 11)].start, bars[(None, 11)].finish) == (1, 3600.0, 5400.0)
    assert timeline.auto_undrawn == {} and timeline.rows_undrawn == {}


def test_what_is_not_drawn_says_why():
    machines = [
        Machine(1, "p1s", ready=True, held=(Held(None, ref=5), Held(600.0, ref=6))),
        Machine(2, "p1s", ready=False, held=(Held(600.0, ref=8),), dispatchable=False, routable=False),
        Machine(3, "p1s", ready=True, held=(Held(90000.0, ref=9), Held(60.0, ref=10))),
    ]
    tail = [_item(20, position=1), _item(21, position=2)]
    # Job 20 fits only printer 1, which never frees in the forecast (row 5 has no estimate): its start
    # is unknown, and so is its printer. Job 21 fits nothing.
    fits = _Fits({(20, 3): NO, (21, 1): NO, (21, 3): NO})
    timeline = _deal(_farm(machines, tail, fits), horizon=24 * 3600)
    assert timeline.rows_undrawn == {6: ("unknown", 1), 8: ("halted", 2), 10: ("later", 3)}
    assert timeline.auto_undrawn == {20: ("unknown", None), 21: ("unplaced", None)}
    assert [bar.queue_item_id for bar in timeline.bars if bar.printer_id == 1] == [5]
    assert next(bar for bar in timeline.bars if bar.queue_item_id == 5).finish is None
