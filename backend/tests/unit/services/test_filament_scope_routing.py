"""N52: the filaments a job's author may print with — the rule, and the router asking it.

Spec: vault ``60-specs/n52-group-filament-scope-spec.md`` §4 (the rule), §5 (what is judged),
§6.1 (the router). The readers that build a scope from the database are in
``tests/integration/test_filament_scope_n52.py``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from backend.app.core.filament_scope import (
    ALL_FILAMENTS,
    NO_FILAMENTS,
    FilamentRule,
    FilamentScope,
    GroupFilamentPolicy,
    clean_rules,
    intersect,
)
from backend.app.services.filament_preflight import DispatchRoutingGuard, feed_signature, planned_nozzle_diameters
from backend.app.services.filament_requirements import PrintRequirements, SourceIdentity
from backend.app.services.filament_routing import (
    RoutingDeferred,
    RoutingPolicy,
    filament_refusal,
    resolve_filament_routing,
)
from backend.app.services.printer_feed_snapshot import FeedSource, PrinterFeedSnapshot


def policy(mode, *rules, name="Team"):
    return GroupFilamentPolicy(name, mode, tuple(FilamentRule(match, value) for match, value in rules))


def scope(*policies):
    """One person: one layer, a filament any of its policies allows."""
    return FilamentScope((tuple(policies),))


def requirements(*slots, model="P1P"):
    return PrintRequirements(
        "ok",
        source_identity=SourceIdentity("synthetic", 1, 1),
        resolved_plate_id=1,
        model=model,
        used_filaments=tuple(
            {
                "slot_id": i + 1,
                "type": "PLA",
                "color": "#FF0000",
                "nozzle_id": 0,
                "used_grams": 1,
                "tray_info_idx": None,
                **s,
            }
            for i, s in enumerate(slots)
        ),
    )


def snapshot(*sources, model="P1P"):
    return PrinterFeedSnapshot(1, model, True, 1, "revision", True, True, True, tuple(sources))


def tray(sid, material="PLA", variant=None, color="FF0000FF", **kwargs):
    return FeedSource(sid, "ams", material, color, variant, (0,), **kwargs)


def route(req, state, filament_scope, routing=None):
    return resolve_filament_routing(req, routing or RoutingPolicy(), state, filament_scope=filament_scope)


# --------------------------------------------------------------------------- #
# The rule (§4)
# --------------------------------------------------------------------------- #


class TestTheRule:
    def test_no_limited_group_is_every_filament(self):
        assert ALL_FILAMENTS.unrestricted
        assert ALL_FILAMENTS.allows("ABS", "GFB99")

    def test_an_allow_list_and_a_block_list(self):
        allow = scope(policy("allow", ("material", "PLA")))
        block = scope(policy("block", ("material", "PLA")))
        assert allow.allows("PLA", None) and not allow.allows("PETG", None)
        assert not block.allows("PLA", None) and block.allows("PETG", None)

    def test_a_filament_any_limited_group_allows_is_allowed(self):
        two = scope(policy("allow", ("material", "PLA"), name="A"), policy("allow", ("material", "PETG"), name="B"))
        assert two.allows("PLA", None) and two.allows("PETG", None)
        assert not two.allows("ABS", None)
        # A block list beside an allow list: what the block list does not name, it allows.
        mixed = scope(policy("allow", ("material", "PLA"), name="A"), policy("block", ("material", "ABS"), name="B"))
        assert mixed.allows("PETG", None)
        assert not mixed.allows("ABS", None)

    def test_a_chat_is_the_intersection_of_its_layers(self):
        group = scope(policy("allow", ("material", "PLA"), ("material", "PETG")))
        person = scope(policy("block", ("material", "PETG")))
        chat = intersect(group, person)
        assert chat.allows("PLA", None)
        assert not chat.allows("PETG", None)  # the person may not
        assert not chat.allows("ABS", None)  # the group does not allow it

    @pytest.mark.parametrize(
        ("rule", "material", "allowed"),
        [
            ("PA-CF", "PAHT-CF", False),  # one material, as routing matches a spool to a channel
            ("PA-CF", "PA12-CF", False),
            ("PETG", "PETG-CF", True),  # PETG-CF is not PETG
            ("PLA", "PLA-S", True),  # a support spool is its own material
            ("pla", " PLA ", False),  # case and padding of the RULE do not matter
        ],
    )
    def test_a_material_is_matched_as_the_router_matches_it(self, rule, material, allowed):
        assert scope(policy("block", ("material", rule))).allows(material.strip(), None) is allowed

    def test_an_id_is_matched_without_case(self):
        block = scope(policy("block", ("filament_id", "gfl99")))
        assert not block.allows("PLA", "GFL99")
        assert block.allows("PLA", "GFL00")

    def test_a_filament_with_neither_material_nor_id_cannot_be_judged_and_is_allowed(self):
        assert scope(policy("allow", ("material", "PLA"))).allows(None, None)
        assert NO_FILAMENTS.allows("", "")
        assert not NO_FILAMENTS.allows("PLA", None)

    def test_by_material_alone_an_id_rule_cannot_refuse(self):
        # The id is unknown: an allow list with an id rule may allow it, a block list of ids may not refuse it.
        assert scope(policy("allow", ("filament_id", "GFL99"))).may_allow_material("PETG")
        assert scope(policy("block", ("filament_id", "GFL99"))).may_allow_material("PLA")
        # A material rule still decides.
        assert not scope(policy("block", ("material", "PLA"))).may_allow_material("PLA")
        assert not scope(policy("allow", ("material", "PLA"))).may_allow_material("PETG")

    def test_the_key_names_the_rules_not_their_order(self):
        first = scope(policy("allow", ("material", "PLA"), ("filament_id", "GFL99")))
        second = scope(policy("allow", ("filament_id", "gfl99"), ("material", "pla")))
        assert first.key == second.key
        assert first.key != scope(policy("block", ("material", "PLA"), ("filament_id", "GFL99"))).key
        assert first.has_id_rules and not scope(policy("block", ("material", "PLA"))).has_id_rules

    def test_rules_are_stored_trimmed_a_material_upper_cased_no_repeat(self):
        assert clean_rules(
            [
                {"match": "material", "value": " petg "},
                {"match": "material", "value": "PETG"},
                {"match": "filament_id", "value": " Pa240002 "},
                {"match": "filament_id", "value": "PA240002"},
                {"match": "colour", "value": "red"},
                {"match": "material", "value": "  "},
            ]
        ) == [{"match": "material", "value": "PETG"}, {"match": "filament_id", "value": "Pa240002"}]


# --------------------------------------------------------------------------- #
# The router (§6.1)
# --------------------------------------------------------------------------- #

BLOCK_PETG = scope(policy("block", ("material", "PETG")))
BLOCK_GFL99 = scope(policy("block", ("filament_id", "GFL99")))


class TestTheRouter:
    def test_a_channel_its_author_may_not_use_is_refused_whatever_is_loaded(self):
        result = route(requirements({"type": "PETG"}), snapshot(tray(0, "PETG")), BLOCK_PETG)
        assert (result.status, result.reason) == ("incompatible", "filament_not_allowed")
        assert result.params["filament"] == "PETG"
        assert result.plan is None

    def test_a_tray_its_author_may_not_use_is_passed_over_for_another(self):
        result = route(requirements({}), snapshot(tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL00")), BLOCK_GFL99)
        assert result.status == "compatible"
        assert result.plan.mapping == [1]

    def test_only_trays_its_author_may_not_use_wait_naming_them(self):
        result = route(requirements({}), snapshot(tray(0, "PLA", "GFL99")), BLOCK_GFL99)
        assert (result.status, result.reason) == ("incompatible", "source_not_allowed")
        assert result.params["blocked"] == "PLA (GFL99)"

    def test_a_tray_wrong_anyway_is_refused_for_what_is_wrong_with_it(self):
        """The scope is asked last: a spool it refuses is one that would otherwise have fitted."""
        result = route(requirements({}), snapshot(tray(0, "PETG")), BLOCK_PETG)
        assert result.reason == "material_mismatch"

    def test_a_tray_not_allowed_beside_one_wrong_anyway_is_the_sentence(self):
        """N2: the spool that would fit is the one the operator can act on."""
        result = route(requirements({}), snapshot(tray(0, "PLA", "GFL99"), tray(1, "PETG")), BLOCK_GFL99)
        assert result.reason == "source_not_allowed"
        assert result.params["blocked"] == "PLA (GFL99)"

    def test_a_pin_on_a_tray_its_author_may_not_use_is_refused(self):
        pinned = RoutingPolicy(mode="pinned", physical_pins={1: {"source_id": 0}})
        state = snapshot(tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL00"))
        result = route(requirements({}), state, BLOCK_GFL99, pinned)
        assert result.plan is None
        assert result.reason == "source_not_allowed"

    def test_an_advertised_profile_does_not_save_a_spool_its_author_may_not_use(self):
        """B03: the rule judges the spool, never what BamDude told the printer it holds."""
        masked = tray(0, "PLA", "GFL99", declared_variant="GFL00")
        assert route(requirements({}), snapshot(masked), BLOCK_GFL99).reason == "source_not_allowed"
        # …and the other way round: a spool allowed in itself is not refused for its advertisement.
        allowed = tray(0, "PLA", "GFL00", declared_variant="GFL99")
        assert route(requirements({}), snapshot(allowed), BLOCK_GFL99).status == "compatible"

    def test_an_override_that_erased_the_id_is_judged_by_its_material_alone(self):
        """§5.1: a channel overridden onto another material with no id — an id rule cannot refuse it."""
        req = requirements({"type": "PETG", "tray_info_idx": "GFG99"})
        onto_pla = RoutingPolicy(filament_overrides=({"slot_id": 1, "type": "PLA"},))
        only_gfl00 = scope(policy("allow", ("filament_id", "GFL00")))
        result = route(req, snapshot(tray(0, "PLA", "GFL00")), only_gfl00, onto_pla)
        assert result.status == "compatible", result.reason
        # A material rule still refuses it.
        assert route(req, snapshot(tray(0, "PLA")), scope(policy("block", ("material", "PLA"))), onto_pla).reason == (
            "filament_not_allowed"
        )
        # Without the override the channel's own id is judged.
        assert route(req, snapshot(tray(0, "PETG", "GFG99")), only_gfl00).reason == "filament_not_allowed"

    def test_the_door_verdict_reads_only_the_plates_own_channels(self):
        """A request's overrides span its plates (#2551): one naming another plate's channel is not this one's."""
        req = requirements({"type": "PLA"})
        elsewhere = RoutingPolicy(filament_overrides=({"slot_id": 7, "type": "PETG"},))
        assert filament_refusal(req, elsewhere, filament_scope=BLOCK_PETG) is None
        here = RoutingPolicy(filament_overrides=({"slot_id": 1, "type": "PETG"},))
        refusal = filament_refusal(req, here, filament_scope=BLOCK_PETG)
        assert (refusal.reason, refusal.params["filament"]) == ("filament_not_allowed", "PETG")

    def test_the_door_verdict_names_every_channel_and_nothing_for_an_unrestricted_author(self):
        req = requirements({"type": "PETG"}, {"type": "ABS"}, {"type": "PLA"})
        refusal = filament_refusal(req, RoutingPolicy(), filament_scope=scope(policy("allow", ("material", "PLA"))))
        assert refusal.slots == (1, 2)
        assert refusal.params["filament"] == "ABS, PETG"
        assert filament_refusal(req, RoutingPolicy(), filament_scope=ALL_FILAMENTS) is None

    def test_a_file_that_names_no_filament_has_no_channel_to_refuse(self):
        raw = PrintRequirements("ok", source_identity=SourceIdentity("synthetic", 1, 1), used_filaments=())
        assert filament_refusal(raw, RoutingPolicy(), filament_scope=NO_FILAMENTS) is None


# --------------------------------------------------------------------------- #
# The dispatch boundary and the latch (§6.1)
# --------------------------------------------------------------------------- #


def a_guard(state, filament_scope, req=None, routing=None):
    req = req or requirements({})
    routing = routing or RoutingPolicy()
    plan = route(req, state, filament_scope, routing).plan
    assert plan is not None
    return DispatchRoutingGuard(
        req,
        routing,
        plan,
        True,
        "revision",
        state.generation,
        planned_nozzle_diameters(req, routing, plan, state),
        False,
        filament_scope=filament_scope,
    )


class TestTheBoundary:
    def test_the_plan_does_not_hold_once_the_author_may_no_longer_use_its_spool(self):
        state = snapshot(tray(0, "PLA", "GFL99"))
        guard = a_guard(state, ALL_FILAMENTS)
        tightened = replace(guard, filament_scope=BLOCK_GFL99)
        with pytest.raises(RoutingDeferred, match="source_not_allowed"):
            tightened.validate(state, mapping=guard.plan.mapping, use_ams=guard.plan.use_ams, plate_id=1)
        with pytest.raises(RoutingDeferred, match="filament_not_allowed"):
            replace(guard, filament_scope=scope(policy("block", ("material", "PLA")))).validate(
                state, mapping=guard.plan.mapping, use_ams=guard.plan.use_ams, plate_id=1
            )

    def test_a_retag_moves_the_feed_only_for_an_author_held_to_an_id_rule(self):
        on = RoutingPolicy(allow_base_material_match=True)
        state = snapshot(tray(0, "PLA", "GFL00", identity="THE-SPOOL"))
        retag = replace(state, sources=(replace(state.sources[0], variant="GFL99"),), revision="moved")
        assert feed_signature(on, state, filament_scope=ALL_FILAMENTS) == feed_signature(
            on, retag, filament_scope=ALL_FILAMENTS
        )
        material_only = scope(policy("block", ("material", "PETG")))
        assert feed_signature(on, state, filament_scope=material_only) == feed_signature(
            on, retag, filament_scope=material_only
        )
        assert feed_signature(on, state, filament_scope=BLOCK_GFL99) != feed_signature(
            on, retag, filament_scope=BLOCK_GFL99
        )

    def test_an_advertisement_alone_does_not_move_it(self):
        on = RoutingPolicy(allow_base_material_match=True)
        state = snapshot(tray(0, "PLA", "GFL00", identity="THE-SPOOL"))
        advertised = replace(state, sources=(replace(state.sources[0], declared_variant="GFL99"),))
        assert feed_signature(on, state, filament_scope=BLOCK_GFL99) == feed_signature(
            on, advertised, filament_scope=BLOCK_GFL99
        )


class TestAnEditsOverrides:
    """N52 §6.3: an edit is judged only when it changes what the job asks for. Both edit doors ask
    ``asked_overrides`` whether its overrides changed."""

    def test_a_legacy_shape_asks_the_same_as_the_schemas(self):
        from backend.app.services.filament_policy import asked_overrides

        legacy = '[{"slot_id": 3, "type": "PLA", "color": "#00FF00"}]'
        full = [{"slot_id": 3, "type": "PLA", "color": "#00FF00", "tray_info_idx": None, "force_color_match": False}]
        assert asked_overrides(legacy) == asked_overrides(full)
        assert asked_overrides(None) == asked_overrides([]) == ()

    def test_a_changed_filament_is_a_change(self):
        from backend.app.services.filament_policy import asked_overrides

        assert asked_overrides([{"slot_id": 3, "type": "PLA"}]) != asked_overrides([{"slot_id": 3, "type": "PETG"}])
        assert asked_overrides([{"slot_id": 3, "type": "PLA"}]) != asked_overrides(
            [{"slot_id": 3, "type": "PLA", "tray_info_idx": "GFA00"}]
        )

    def test_an_override_the_schema_refuses_is_compared_as_stored(self):
        from backend.app.services.filament_policy import asked_overrides

        assert asked_overrides([{"slot_id": 0}]) == ({"slot_id": 0},)
