"""Whether a printer is laying down layers right now.

``layer_num`` alone does not say it: a P1S ticks the counter during its pre-print
calibration, about half an hour before anything is printed (upstream #1837).

The guard taken from upstream asked ``mc_print_sub_stage`` alone, and an A1 sends
``1`` there through the whole print (#166). The field is not a stage: Bambu Studio
parses it and uses it for nothing. The stage is ``stg_cur``, and ``0`` is its
"Printing", so a printer that says so is believed whatever the sub-stage. A
sub-stage beside any other stage still holds back, as it always did.

A leaf module with no imports of its own.
"""

_STAGE_PRINTING = 0


def is_laying_down_layers(state) -> bool:
    if state.state != "RUNNING":
        return False
    if getattr(state, "mc_print_sub_stage", 0) in (None, 0):
        return True
    return getattr(state, "stg_cur", None) == _STAGE_PRINTING
