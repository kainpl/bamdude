from dataclasses import replace

from backend.app.services.order_fulfilment import DispatchProgress, LineState, OrderState, dispatch_progress


def test_unreceived_purchases_are_not_on_hand_but_printed_units_count():
    bought = LineState(
        line_id=1,
        product_id=1,
        product_name="Purchased",
        mode="product",
        ordered=10,
        from_finished=0,
        kits_reserved=0,
        can_assemble=0,
        can_receive=5,
        held=2,
        issued=3,
        bought_only=True,
    )
    printed = replace(bought, line_id=2, product_name="Printed", bought_only=False)
    state = OrderState(lines=[bought, printed], ordered=20, issued=6, held=4, fully_issued=False, can_issue=14)

    assert dispatch_progress(state) == DispatchProgress(
        ordered=20, issued=6, held=4, available=9, outstanding=14, shortfall=5
    )


def test_dispatch_is_capped_at_the_unissued_quantity():
    state = OrderState(lines=[], ordered=10, issued=7, held=3, fully_issued=False, can_issue=6)

    progress = dispatch_progress(state)

    assert progress.available == progress.outstanding == 3
    assert progress.shortfall == 0
