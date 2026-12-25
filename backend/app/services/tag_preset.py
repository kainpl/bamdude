"""A spool's own preset wins over a Bambu tag's profile (C33, upstream #3514).

When the AMS reads a Bambu Lab tag, the firmware sets the slot to the profile on
the tag ("Bambu PLA Basic"). A spool given its own preset in the inventory (a
filament of its own, another brand's profile, a tuned copy) lost it on every
load: the tag auto-assign and the re-read of a slot that kept its assignment
only sent the K-profile, so the spool had to be assigned by hand again.

Now, when the slot plan of such a spool -- the one the manual assign publishes
(``inventory.spool_slot_plan`` / ``spoolman_inventory.spoolman_slot_plan``) --
names another filament than the slot reports, or the same filament under a
user's or shared preset (``PFUS`` / ``PFCN``), the plan is sent the way a manual
assign sends it, its K-profile included. A spool that names no preset of its
own, a plan that is the material's stand-in, and a plan that had to be degraded
(``SlotAssignmentPlan.degraded``) send nothing: a generic profile over the tag's
real one would only be worse. A slot that gets the spool's preset shows as user
configured in Bambu Studio (the pen, not the eye), as after a manual assign, and
leaves the backup group of its twins (spec §P, L4).

When to decide -- the upstream rule, ported as is. On a new load (a tag
auto-assign, linking a tag in a slot), and on a slot that kept its assignment
when the tag is read again: a reload, a Re-read RFID or a power cycle puts the
tag's profile back. The id the tag set at the load is kept, and a later change
counts as a tag read only when it brings that id back: a filament picked for the
slot in the slicer or on the printer stays. Before any load was seen (BamDude
restarted since) the tag's id is unknown: a change to one of Bambu's own ids
(GF...) counts, as a tag sets only those. Not on every AMS report: the printer
may answer with another id than the one sent, so after a send its answer is the
new baseline. Not on the first report after BamDude starts: the slot was set
before, and what was picked for it since stays. A slot that reports empty
forgets its id (:func:`forget_empty_slots`), so loading it again is a change.
BamDude's own Re-read RFID decides too when the id stays the same
(``tag_read``): the spool may have been given its preset while the slot was
already on the tag's profile. (Upstream's queue read before a job does not exist
here.) Never into the slot a running print feeds from, whichever door asks
(:func:`backend.app.services.slot_feeding.running_print_feeds`; on a direct rack a
tray loaded into a docked hotend too). An ordinary report of such a slot is not
recorded; a load or a tag read there (a tag linked in a fed slot, a reel put in
after a runout, a re-read mid-print) leaves the slot awaiting a load, the mark an
empty report leaves, so the first report after the print decides it -- as the
pending pre-config waits for the print (G03 consilium r8, R8-L2). A restart in
between forgets it: the first report after a restart decides nothing. A Spoolman
slot's load is seen as its empty report before it, never by the Spoolman ledger as
upstream: the AMS pass writes no ledger row, so a row naming another spool would
make every restart a load. Narrower than the inventory's, which has the tag
auto-assign as well: a Spoolman reel swapped while the printer was out of sight,
its empty report unseen, is no load until a re-read or a reload. A load or a tag
read decided here also makes the slot's weight due on an H3C / P3C, whether a
preset goes out or not: the tray shows the tag's own weight again (G03 §W4).

Accepted residuals of the port, as upstream: the tag's id lives in memory only, so
after a restart a Bambu id picked for the slot in the slicer or on the printer
counts as the tag read again; an exception inside a send records nothing more, so
that report is not decided again until the slot's id changes (a lasting error
would otherwise repeat on every AMS report), while a send that never left is. One
the printer refused is sent once more per load, when its read-back times out
(:func:`claim_retry`, upstream #4037).

Whose presets (spec §P3). The plan is resolved by our local identity, as the
manual assign resolves it; nothing asks the network. A slot assignment that a
person's door wrote carries its ``preset_owner_identity``, and that is used. A
tag read is nobody's act: then the owner of the preset rows the spool names
resolves them when the rows name exactly one owner (:func:`preset_owner`), and
the assignment takes that identity as a manual door would write it; rows of two
owners are not supported and send nothing. Spoolman's slot plan is not owner
scoped (as its assign route), so it needs no owner.

Every caller holds the printer's assignment lock (``main._get_ams_assignment_lock``):
the printer's answer to a send must not be weighed before the send is recorded.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


@dataclass
class _Seen:
    spool_key: str
    tray_info_idx: str | None  # None: decide on the next report, whatever it says
    awaiting_answer: bool = False  # a preset was sent; the next id is the printer's answer
    tag_idx: str = ""  # the id the tag set at the load; "" when no load was seen
    sent_idx: str = ""  # the filament id of the preset last sent here
    retried: bool = False  # the send did not take and went out a second time (upstream #4037)


# (printer_id, ams_id, tray_id) -> what the slot last reported, for one spool.
_seen: dict[tuple[int, int, int], _Seen] = {}


def forget_empty_slots(printer_id: int, ams_data: list) -> None:
    """A slot this AMS report shows empty has no filament id: loading it again is a change."""
    for unit in ams_data or []:
        if not isinstance(unit, dict):
            continue
        try:
            ams_id = int(unit.get("id", 0))
        except (TypeError, ValueError):
            continue
        for tray in unit.get("tray") or []:
            if not isinstance(tray, dict) or tray.get("tray_type"):
                continue
            try:
                key = (printer_id, ams_id, int(tray.get("id", 0)))
            except (TypeError, ValueError):
                continue
            seen = _seen.get(key)
            if seen is None:
                # Empty since BamDude started: whatever is loaded next is a load,
                # also a spool whose assignment outlived the restart.
                _seen[key] = _Seen("", "")
            else:
                seen.tray_info_idx = ""
                seen.awaiting_answer = False


def _same_id(a: str | None, b: str | None) -> bool:
    return (a or "").strip().upper() == (b or "").strip().upper()


def _can_be_tags(tray_info_idx: str) -> bool:
    """A Bambu tag sets one of Bambu's own filament ids (GFA00, GFL99...)."""
    return tray_info_idx.strip().upper().startswith("GF")


def _is_tag_read(seen: _Seen, tray_info_idx: str) -> bool:
    """Whether ``tray_info_idx`` can be the tag's profile, read again."""
    if seen.tag_idx:
        return _same_id(tray_info_idx, seen.tag_idx)
    # No load seen since BamDude started, so the tag's id is not known: any of
    # Bambu's own ids may be it, a custom filament picked for the slot is not.
    return _can_be_tags(tray_info_idx)


def _should_decide(
    key: tuple[int, int, int], spool_key: str, tray_info_idx: str, new_load: bool, tag_read: bool = False
) -> bool:
    """Record what the slot reports; True when the spool's preset is to be weighed now.

    ``tag_read``: BamDude read the tag again (Re-read RFID), so a slot on the
    tag's profile is decided on although its id did not change.
    """
    seen = _seen.get(key)
    if seen is None or seen.spool_key != spool_key:
        loaded_after_empty = seen is not None and seen.tray_info_idx == ""
        load = new_load or loaded_after_empty
        _seen[key] = _Seen(spool_key, tray_info_idx, tag_idx=tray_info_idx if load else "")
        return load or (tag_read and _can_be_tags(tray_info_idx))
    if seen.tray_info_idx == "":
        # The same spool loaded again after the slot reported empty.
        seen.tray_info_idx = tray_info_idx
        seen.tag_idx = tray_info_idx
        seen.retried = False
        return True
    if tag_read:
        # Not on the tag's profile (the re-read still running, say): the report
        # that brings it back decides instead.
        if not _is_tag_read(seen, tray_info_idx):
            return False
        seen.tray_info_idx = tray_info_idx
        seen.awaiting_answer = False
        return True
    if seen.awaiting_answer:
        if _same_id(tray_info_idx, seen.tray_info_idx):
            return False  # a report from before the printer applied the send
        seen.tray_info_idx = tray_info_idx
        seen.awaiting_answer = False
        # The printer's answer is another id than the tag's (a calibration entry,
        # P...); the tag's own id is the tag read again before the answer came.
        return not _same_id(tray_info_idx, seen.sent_idx) and _is_tag_read(seen, tray_info_idx)
    if _same_id(seen.tray_info_idx, tray_info_idx):
        return False
    seen.tray_info_idx = tray_info_idx
    # Only the tag's profile back is the tag read again: another filament was
    # picked for the slot on purpose and stays.
    return _is_tag_read(seen, tray_info_idx)


def _weight_follows_the_read(key: tuple[int, int, int]) -> None:
    """A load or a tag read decided here: the tray shows the tag's own weight again, so the slot's weight from
    the inventory is due (G03 §W4, input 2). The AMS push's own pass sends it; a preset sent now is
    followed by its weight once the printer accepts it."""
    from backend.app.services import slot_filament_weight

    slot_filament_weight.mark_pending(key)


def _sent(key: tuple[int, int, int], ok: bool, sent_idx: str = "") -> None:
    seen = _seen.get(key)
    if seen is None:
        return
    if ok:
        seen.awaiting_answer = True
        seen.sent_idx = sent_idx
    else:
        # Nothing reached the printer: the next report decides again.
        seen.tray_info_idx = None


def claim_retry(printer_id: int, ams_id: int, tray_id: int, expected_idx: str) -> bool:
    """True once per load when the preset sent over the tag did not take and is to be sent again (upstream #4037).

    Asked when the read-back of a send times out. A printer can refuse the send right after it read the tag; the
    slot then keeps the tag's id, which the wait for the printer's answer takes for a report from before the send,
    so nothing else would try. Only for this module's own send, still waiting for its answer (a report with another
    id ends the wait), and once per load: a printer that keeps refusing is not asked for ever. Whether it goes out
    is decided as after a Re-read RFID: only over the tag's profile, never over a filament picked meanwhile.
    """
    seen = _seen.get((printer_id, ams_id, tray_id))
    if (
        seen is None
        or seen.retried
        or not seen.awaiting_answer
        or not seen.sent_idx
        or not _same_id(seen.sent_idx, expected_idx)
    ):
        return False
    seen.retried = True
    return True


def differs(plan, current_tray_info_idx: str) -> str:
    """The filament id the spool's own plan gives the slot when it is not what the tag set, else "".

    Another filament than the slot reports, or the same filament under a user's or
    shared preset (``PFUS`` / ``PFCN``): a tuned copy of Bambu PLA Matte keeps the
    filament id GFA01 the tag sets. Bambu's own presets do not all follow the
    GFxxx -> GFSxxx naming (#3387), so the setting id's prefix is the test, not its
    form. A stand-in or a degraded plan is no preset of the spool's own.
    """
    if plan is None or plan.stand_in or plan.degraded is not None or not plan.tray_info_idx:
        return ""
    if not _same_id(plan.tray_info_idx, current_tray_info_idx):
        return plan.tray_info_idx
    return plan.tray_info_idx if (plan.setting_id or "").upper().startswith(("PFUS", "PFCN")) else ""


async def preset_owner(db: AsyncSession, spool) -> tuple[bool, str | None]:
    """Whose presets resolve the spool's own preset when no person acts (spec §P3).

    ``(True, None)``: a system preset, or stored rows nobody owns -- resolved without
    anyone. ``(True, identity)``: the rows the spool names have exactly one owner,
    a cloud mirror's ``owner_user_id`` or a shared local preset's Bambu copy's
    ``bambu_pushed_owner_identity``. ``(False, None)``: rows of two owners; not
    supported. The rows are the ones :func:`filament_identity.resolve_spool` and the
    plan read: a user family's presets (a P-hash the catalogue does not know), else
    the mirror the stored preset string names.
    """
    from backend.app.models.user import User
    from backend.app.models.user_filament import UserFilamentPreset
    from backend.app.services.filament_identity import bambu_preset_id
    from backend.app.utils import filament_catalog as catalog

    family = (getattr(spool, "filament_family_id", None) or "").strip()
    raw = (getattr(spool, "slicer_filament", None) or "").strip()
    rows: list = []
    if family:
        if catalog.get_family(family) is not None:
            return True, None
        rows = [
            row
            for row in (
                await db.execute(select(UserFilamentPreset).where(UserFilamentPreset.family_filament_id == family))
            )
            .scalars()
            .all()
            if bambu_preset_id(row) is not None
        ]
    elif raw:
        base = raw.split("_")[0] if raw.startswith("GF") and "_" in raw else raw
        if catalog.get_family(base) is not None or catalog.preset_for_setting_id(raw) is not None:
            return True, None
        rows = list((await db.execute(select(UserFilamentPreset).where(UserFilamentPreset.cloud_id == base))).scalars())
        if not rows and raw.isdigit():
            rows = list(
                (
                    await db.execute(select(UserFilamentPreset).where(UserFilamentPreset.local_preset_id == int(raw)))
                ).scalars()
            )
    owners: set[str] = set()
    user_ids = {row.owner_user_id for row in rows if row.owner_user_id is not None}
    if user_ids:
        identities = (await db.execute(select(User.account_identity).where(User.id.in_(user_ids)))).scalars().all()
        owners.update(identity for identity in identities if identity)
    owners.update(
        row.bambu_pushed_owner_identity
        for row in rows
        if row.owner_user_id is None and row.source == "local" and row.bambu_pushed_owner_identity
    )
    if len(owners) > 1:
        return False, None
    return True, next(iter(owners), None)


def _held_while_fed(key: tuple[int, int, int], spool_key: str, new_load: bool, tag_read: bool) -> bool:
    """Whether a running print feeds from this slot now, by the printer's live status.

    A load or a tag read held so is kept as a load awaited: the first report after
    the print decides it (R8-L2). An ordinary report is not recorded.
    """
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.slot_feeding import running_print_feeds

    printer_id, ams_id, tray_id = key
    if not running_print_feeds(printer_manager.get_status(printer_id), ams_id, tray_id, printer_id=printer_id):
        return False
    if new_load or tag_read:
        _seen[key] = _Seen(spool_key, "")
    return True


async def _announce(db: AsyncSession, printer_id: int, ams_id: int, tray_id: int) -> None:
    """Commit the slot's change and tell the pages to read the slot again. Never raises."""
    try:
        await db.commit()
        from backend.app.core.websocket import ws_manager

        await ws_manager.broadcast(
            {"type": "spool_assignment_changed", "printer_id": printer_id, "ams_id": ams_id, "tray_id": tray_id}
        )
    except Exception as exc:  # noqa: BLE001 — the send went out; only the page refresh is lost
        logger.warning("Slot AMS%d-T%d preset change not announced: %s", ams_id, tray_id, exc)


async def apply_internal_spool_preset(
    db: AsyncSession,
    *,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    spool,
    current_tray: dict,
    new_load: bool,
    owner_identity: str | None = None,
    tag_read: bool = False,
) -> bool:
    """Send an inventory spool's own preset over the tag's profile (see the module docstring).

    ``new_load``: the spool was just assigned to the slot from its tag.
    ``owner_identity``: the slot assignment's own ``preset_owner_identity``, when a
    person's door wrote one. ``tag_read``: BamDude's Re-read RFID was used on the
    slot. Returns True when the preset was sent. Never raises.
    """
    current_idx = str(current_tray.get("tray_info_idx") or "")
    key = (printer_id, ams_id, tray_id)
    if (
        spool is None
        or not current_idx
        or _held_while_fed(key, f"inventory:{spool.id}", new_load, tag_read)
        or not _should_decide(key, f"inventory:{spool.id}", current_idx, new_load, tag_read)
    ):
        return False
    _weight_follows_the_read(key)
    if not (spool.filament_family_id or spool.slicer_filament):
        return False  # no preset of its own: the tag's profile stays
    try:
        from backend.app.api.routes.inventory import apply_spool_to_slot_via_mqtt, spool_slot_plan
        from backend.app.models.spool_assignment import SpoolAssignment

        identity = owner_identity
        if identity is None:
            supported, identity = await preset_owner(db, spool)
            if not supported:
                logger.info(
                    "Spool %d: its preset rows name several owners; not applied over the tag on printer %d AMS%d-T%d "
                    "(not supported)",
                    spool.id,
                    printer_id,
                    ams_id,
                    tray_id,
                )
                return False
        try:
            plan = await spool_slot_plan(db, spool, printer_id, ams_id, tray_id, preset_owner_identity=identity)
        except ValueError:
            return False
        sent_idx = differs(plan, current_idx)
        if not sent_idx:
            return False
        sent = await apply_spool_to_slot_via_mqtt(
            db=db,
            current_user=None,
            spool=spool,
            printer_id=printer_id,
            ams_id=ams_id,
            tray_id=tray_id,
            current_tray_info_idx=current_idx,
            current_tray_type=str(current_tray.get("tray_type") or ""),
            preset_owner_identity=identity,
        )
        if sent and identity is not None and owner_identity is None:
            # The assignment resolves its preset as this send did, as a person's door
            # would have written it (the slot-matches-what-we-wrote check reads it).
            await db.execute(
                update(SpoolAssignment)
                .where(
                    SpoolAssignment.printer_id == printer_id,
                    SpoolAssignment.ams_id == ams_id,
                    SpoolAssignment.tray_id == tray_id,
                    SpoolAssignment.spool_id == spool.id,
                    SpoolAssignment.preset_owner_identity.is_(None),
                )
                .values(preset_owner_identity=identity)
            )
    except Exception as exc:  # noqa: BLE001 — never in the way of the AMS pass
        logger.warning("Spool %s preset not applied over the tag on AMS%d-T%d: %s", spool.id, ams_id, tray_id, exc)
        return False
    _sent(key, bool(sent), sent_idx)
    if sent:
        await _announce(db, printer_id, ams_id, tray_id)
        logger.info(
            "Spool %d: its own preset %s applied over the tag's profile on printer %d AMS%d-T%d",
            spool.id,
            plan.setting_id or sent_idx,
            printer_id,
            ams_id,
            tray_id,
        )
    return bool(sent)


async def apply_spoolman_spool_preset(
    db: AsyncSession,
    *,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    spoolman_spool: dict,
    current_tray_info_idx: str,
    new_load: bool,
    tag_read: bool = False,
) -> bool:
    """:func:`apply_internal_spool_preset` for a Spoolman spool. Never raises.

    The spool's own preset is its K link's family or the preset stored on it
    (``spoolman_slot_plan``); a stand-in for its material is none.
    """
    spool_id = spoolman_spool.get("id") if isinstance(spoolman_spool, dict) else None
    if spool_id is None or not current_tray_info_idx:
        return False
    key = (printer_id, ams_id, tray_id)
    spool_key = f"spoolman:{spool_id}"
    if _held_while_fed(key, spool_key, new_load, tag_read) or not _should_decide(
        key, spool_key, current_tray_info_idx, new_load, tag_read
    ):
        return False
    _weight_follows_the_read(key)
    try:
        from backend.app.api.routes._spoolman_helpers import _map_spoolman_spool
        from backend.app.api.routes.spoolman_inventory import apply_spoolman_spool_to_slot, spoolman_slot_plan
        from backend.app.services.spoolman_spool_identity import stamp_of

        mapped = _map_spoolman_spool(spoolman_spool)
        stamp = stamp_of(spoolman_spool)
        try:
            plan, _link = await spoolman_slot_plan(
                db,
                mapped=mapped,
                spoolman_spool_id=int(spool_id),
                spool_registered=stamp,
                printer_id=printer_id,
                ams_id=ams_id,
                tray_id=tray_id,
            )
        except ValueError:
            return False
        sent_idx = differs(plan, current_tray_info_idx)
        if not sent_idx:
            return False
        sent = await apply_spoolman_spool_to_slot(
            db,
            mapped=mapped,
            spoolman_spool_id=int(spool_id),
            spool_registered=stamp,
            printer_id=printer_id,
            ams_id=ams_id,
            tray_id=tray_id,
            source="tag",
        )
    except Exception as exc:  # noqa: BLE001 — never in the way of the AMS pass
        logger.warning(
            "Spoolman spool %s preset not applied over the tag on AMS%d-T%d: %s", spool_id, ams_id, tray_id, exc
        )
        return False
    _sent(key, bool(sent), sent_idx)
    if sent:
        await _announce(db, printer_id, ams_id, tray_id)
        logger.info(
            "Spoolman spool %s: its own preset %s applied over the tag's profile on printer %d AMS%d-T%d",
            spool_id,
            plan.setting_id or sent_idx,
            printer_id,
            ams_id,
            tray_id,
        )
    return bool(sent)
