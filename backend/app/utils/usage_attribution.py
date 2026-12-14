"""Which physical tray fed a one-slot print, and which spool sat in it.

A projection over two sources of boundaries, read-only over both:

* the tray chronology — ``state.tray_change_log``, written by ``bambu_mqtt``
  every time ``tray_now`` moves during a print;
* the usage journal (``print_usage_events``) — spool identities frozen at the
  moment they changed: the print start, a tray change, a reel loaded into a
  slot, a runout.

Both inventory writers (``usage_tracker`` and ``spoolman_tracking``) read the
same intervals, so they cannot attribute a print differently.

⚠️ Each interval is charged exactly once, and the same spool may legitimately
feed several of them (a print that leaves a tray and comes back to it). The
writers once skipped a tray they had already charged, which silently dropped
every later stretch of it — a P1S with a BMCU reports ``tray_now=254`` for a
moment on every load, so a refill mid-print came back to the same tray and the
new reel's whole share was lost (vault ``bmcu-same-tray-segment-loss``).

The single-tray case (a normalized chronology of at most one entry) is not
this module's question: the journal's own per-tray boundaries
(``usage_tracker.journal_boundaries_for_tray``) answer it, as before.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.utils.direct_rack import hotend_of_tray
from backend.app.utils.tray_ids import EXTERNAL_DEPUTY_ID, EXTERNAL_MAIN_ID, as_int, is_external_id

#: A tray chronology entry for a stretch nobody observed (post-rebuild F-R4): tray reports
#: lost while a joined print's journal waited for its seed, or a seed that never came. From
#: its layer to the next entry the feed is unknown — an explicitly unattributed interval,
#: never the tray the chronology named before it.
UNKNOWN_FEED = -1


@dataclass(frozen=True)
class FeedInterval:
    """One stretch of the print fed from one tray by one spool.

    ``frozen`` says who names the spool. True: the journal named it, and a
    ``None`` id is explicitly unattributed — the live slot assignment must not
    fill the gap against a journal boundary. False: the journal holds no spool
    boundary for this tray, so the writer resolves it as it always has (start
    snapshot, live assignment, Spoolman tag).
    """

    start_layer: int
    tray: int
    spool_id: int | None
    spoolman_spool_id: int | None
    frozen: bool


def fed_slots(filament_usage: list[dict] | None) -> list[dict]:
    """The ``filament_usage`` entries the print feeds, in order (upstream #3939).

    Those the slicer weighs above 0 g, and those it lists at 0.00 g while
    marking them used (``slicer_used``, ``threemf_tools.slice_filament_is_used``):
    a support filament the G-code switches to for a few millimetres is a
    filament of the print, so a plate with one weighed filament and such a
    support filament is not a single-filament print. Empty when nothing is
    weighed: a slice with no weights at all says nothing about which filaments
    it feeds.

    The one answer to "one slot or several" in both writers. The ``tray_now``
    fallback of a print with no mapping stays on the weighed slots alone, as
    upstream's: without a mapping a 0 g support slot names no tray.
    """
    usage = [u for u in filament_usage or [] if isinstance(u, dict)]
    if not any((u.get("used_g") or 0) > 0 for u in usage):
        return []
    return [u for u in usage if (u.get("used_g") or 0) > 0 or u.get("slicer_used")]


def chronology_splits(tray_changes: list[tuple[int, int]] | None) -> bool:
    """Does a NORMALIZED chronology decide the print's attribution interval by interval?

    When it moved between trays — and when it names a feed nobody observed, even as its only
    entry: an explicit unknown is evidence, and must reach the same not-recorded attribution
    as an unknown among several, never the single-tray ladder that would charge a reel. An
    empty chronology is no evidence at all and keeps the ladder.
    """
    entries = list(tray_changes or [])
    return len(entries) > 1 or any(tray == UNKNOWN_FEED for tray, _layer in entries)


def chronology_with_journal(
    tray_changes: list[tuple[int, int]] | None, journal_events: list | None
) -> list[tuple[int, int]]:
    """The raw chronology a writer reads, reconciled with the unknown feeds the journal holds
    (post-rebuild F5).

    The chronology lives in the MQTT client's memory; an unknown feed the journal stated while no
    client could take it (a restart replay that could not be written) is in the journal only. A
    persisted ``UNKNOWN_FEED`` row the memory does not hold makes the memory stale from its
    layer: what came before stays, the unknown feed follows, and after it only what the journal
    recorded after the marker — the next real feed closes the stretch; what the stale memory says
    about it is not believed. When the memory holds the marker, the tray changes after it are the
    memory's and the journal's together: a later feed the journal recorded is never hidden.

    ``tray_changes`` None: there is no memory at all (no printer state, post-rebuild F6) — the
    journal is the chronology, its start and its tray changes in journal order.
    """
    from backend.app.models.print_usage_event import EVENT_START, EVENT_TRAY_CHANGE

    if tray_changes is None:
        tray_changes = [
            (e.global_tray_id, e.layer_num)
            for e in sorted(journal_events or [], key=lambda e: e.id)
            if e.event in (EVENT_START, EVENT_TRAY_CHANGE) and e.global_tray_id is not None
        ]
    chronology = [tuple(entry) for entry in (tray_changes or [])]
    memory = set(chronology)  # what the client's memory itself holds, before any reconciling
    events = sorted(
        (e for e in (journal_events or []) if e.event == EVENT_TRAY_CHANGE and e.global_tray_id is not None),
        key=lambda e: e.id,
    )
    for marker in events:
        if marker.global_tray_id != UNKNOWN_FEED:
            continue
        unknown = (UNKNOWN_FEED, marker.layer_num)
        if unknown in memory:
            at = len(chronology) - 1 - chronology[::-1].index(unknown)
            before, remembered = chronology[:at], chronology[at + 1 :]
        else:  # the memory is stale from the marker's layer
            before, remembered = [entry for entry in chronology if entry[1] < marker.layer_num], []
        recorded = [(e.global_tray_id, e.layer_num) for e in events if e.id > marker.id]
        after = list(remembered)
        for entry in recorded:
            if entry not in after:
                after.append(entry)
        after.sort(key=lambda entry: entry[1])  # stable: within a layer, the memory's order first
        chronology = [*before, unknown, *after]
    return chronology


def not_recorded_tray(trays: list[int]) -> int:
    """The tray a weight that could not be divided is reported under (spec r2 R6).

    One tray named the whole way — several reels in it — is that tray: the slot is known, only
    the reels' shares are not. Several trays, or a feed nobody observed, is ``UNKNOWN_FEED``
    ("?"): no tray may be shown a figure that was never measured for it.
    """
    named = set(trays)
    if len(named) == 1 and UNKNOWN_FEED not in named:
        return next(iter(named))
    return UNKNOWN_FEED


def normalize_tray_changes(tray_changes: list[tuple[int, int]] | None) -> list[tuple[int, int]]:
    """The tray chronology at the resolution the layer number gives.

    An entry followed by another on the SAME layer fed nothing that layer
    granularity can see, and is dropped; neighbouring entries of the same tray
    then merge. This is a projection rule, not proof that nothing was extruded
    — a layer is a coarse unit — and it must run before any fallback weight
    split: the equal-split fallback gives every entry a share, zero-length ones
    included. The open last entry is never zero-length, whatever layer it
    started on. The raw log is not modified.
    """
    entries = list(tray_changes or [])
    kept = [entry for idx, entry in enumerate(entries) if idx + 1 >= len(entries) or entries[idx + 1][1] > entry[1]]
    merged: list[tuple[int, int]] = []
    for tray, layer in kept:
        if merged and merged[-1][0] == tray:
            continue
        merged.append((tray, layer))
    return merged


def sole_feeding_tray(tray_changes: list[tuple[int, int]] | None) -> int | None:
    """The tray a chronology that MOVED proves fed the whole print, or None.

    ``[(A, 0), (B, 0)]`` — the tray left loaded at print start, then the real
    feeder on layer 0 — normalizes to B alone. The raw log was the tray split's
    evidence, and that evidence outranks the dispatched mapping and the start
    tray (#957); losing it to the single-tray ladder charged the whole print to
    a reel that fed nothing. A log of one entry never moved and proves nothing
    new, so it stays with the ladder.
    """
    entries = list(tray_changes or [])
    if len(entries) < 2:
        return None
    normalized = normalize_tray_changes(entries)
    return normalized[0][0] if len(normalized) == 1 and normalized[0][0] != UNKNOWN_FEED else None


def _identity_events(events: list, tray: int) -> list:
    """Events that say which spool sat in ``tray`` from their layer on, in journal order."""
    from backend.app.models.print_usage_event import EVENT_SPOOL_LOADED, EVENT_START, EVENT_TRAY_CHANGE

    return [
        e
        for e in events
        if e.global_tray_id == tray and e.event in (EVENT_START, EVENT_TRAY_CHANGE, EVENT_SPOOL_LOADED)
    ]


def _refill_layers(events: list, tray: int) -> dict[int, int]:
    """The layer each refill of ``tray`` feeds from, by event id.

    The first reel loaded into a tray after it ran out (and before its next
    runout) fed from the RUNOUT's layer: the print stood there until the new
    reel was in, however much later the operator named it. That is the rule
    ``usage_tracker.journal_boundaries_for_tray`` splits a single tray by, so
    the two paths agree on the same refill.
    """
    from backend.app.models.print_usage_event import EVENT_RUNOUT, EVENT_SPOOL_LOADED

    runouts = [e for e in events if e.event == EVENT_RUNOUT and e.global_tray_id == tray]
    loads = [e for e in events if e.event == EVENT_SPOOL_LOADED and e.global_tray_id == tray]
    layers: dict[int, int] = {}
    for idx, runout in enumerate(runouts):
        next_id = runouts[idx + 1].id if idx + 1 < len(runouts) else None
        load = next((e for e in loads if e.id > runout.id and (next_id is None or e.id < next_id)), None)
        if load is not None:
            layers[load.id] = runout.layer_num
    return layers


def tail_adopted_load(episode, events: list):
    """The reel the feed came back with, when BamDude named it only after the return.

    A ``feed_return`` freezes the binding at that moment. When it still names the reel the
    tail started with, nothing in BamDude knew the new reel yet — the operator swapped it at
    the printer and assigned it later. Then the first reel loaded into the origin after the
    return, before the origin's next runout or tail and before the feed moves to another
    tray, is the one that has been feeding since the return (post-rebuild review).
    """
    from backend.app.models.print_usage_event import (
        EVENT_FEED_RETURN,
        EVENT_RUNOUT,
        EVENT_SPOOL_LOADED,
        EVENT_TAIL_START,
        EVENT_TRAY_CHANGE,
    )

    close = episode.close
    if close is None or close.event != EVENT_FEED_RETURN:
        return None
    if (close.spool_id, close.spoolman_spool_id) != (episode.start.spool_id, episode.start.spoolman_spool_id):
        return None
    for e in sorted(events, key=lambda e: e.id):
        if e.id <= close.id:
            continue
        if e.event == EVENT_TRAY_CHANGE:
            return None
        if e.global_tray_id != episode.origin:
            continue
        if e.event in (EVENT_RUNOUT, EVENT_TAIL_START):
            return None
        if e.event == EVENT_SPOOL_LOADED:
            return e
    return None


def tail_owned_ids(events: list, episodes: list) -> set[int]:
    """Origin rows a tail episode owns: assignments during the tail and the tail's own runout.

    An assignment while the tube still feeds the old reel names the reel now in the slot —
    identity, not a feed boundary; a runout inside the episode is the tail running dry, not
    a new reel's. Neither may act as a boundary of its own: the episode supplies the
    boundary from its ``feed_return`` (post-rebuild F-R3/F-R4).
    """
    from backend.app.models.print_usage_event import EVENT_RUNOUT, EVENT_SPOOL_LOADED

    owned = {
        e.id
        for ep in episodes
        for e in events
        if e.global_tray_id == ep.origin and e.event in (EVENT_RUNOUT, EVENT_SPOOL_LOADED) and ep.contains(e)
    }
    # A reel the return fed but BamDude named later is the episode's own identity too.
    owned.update(adopted.id for ep in episodes if (adopted := tail_adopted_load(ep, events)) is not None)
    return owned


def tail_identity_changes(episode, events: list) -> list[tuple[int, int | None, int | None, tuple[int, int]]]:
    """Who fed a tail episode's origin from where: ``(layer, spool_id, spoolman_id, order)``.

    * closed by a ``feed_return`` observed live: the reel bound then, from its layer — or,
      when the return still named the outgoing reel, the reel assigned after it
      (``tail_adopted_load``);
    * a ``feed_return`` first seen after an observation gap: from the tail's last proven
      layer (its start, or its own runout) to the return nobody is named — the return's
      layer is the observed one, not the historical one;
    * still open after the tail ran dry (its runout): nobody from that runout — no boundary
      is invented and the old reel is not handed the rest;
    * still open, or closed by another AMS tray: nothing — the old reel kept feeding, and a
      backup is the chronology's to say.

    ``order`` sorts the changes into journal order.
    """
    from backend.app.models.print_usage_event import EVENT_FEED_RETURN, EVENT_RUNOUT, KIND_GAP

    runouts = [
        e for e in events if e.event == EVENT_RUNOUT and e.global_tray_id == episode.origin and episode.contains(e)
    ]
    close = episode.close
    if close is not None and close.event == EVENT_FEED_RETURN:
        changes = []
        if close.kind == KIND_GAP:
            last_tail = max([episode.start.layer_num] + [r.layer_num for r in runouts])
            if last_tail < close.layer_num:
                changes.append((last_tail, None, None, (close.id, 0)))
        named = tail_adopted_load(episode, events) or close
        changes.append((close.layer_num, named.spool_id, named.spoolman_spool_id, (close.id, 1)))
        return changes
    if close is None and runouts:
        return [(runouts[-1].layer_num, None, None, (runouts[-1].id, 0))]
    return []


def _has_spool_boundary(events: list, tray: int) -> bool:
    from backend.app.models.print_usage_event import EVENT_RUNOUT, EVENT_SPOOL_LOADED

    return any(e.global_tray_id == tray and e.event in (EVENT_RUNOUT, EVENT_SPOOL_LOADED) for e in events)


def feed_intervals(tray_changes: list[tuple[int, int]] | None, journal_events: list | None) -> list[FeedInterval]:
    """Feed intervals of a one-slot print that moved between trays.

    ``tray_changes`` is the raw chronology; it is normalized here. Returns
    ``[]`` when, normalized, it names at most one tray — the journal's per-tray
    boundaries answer that case. Otherwise one interval per normalized entry,
    each split further where the journal shows another reel loaded into that
    very tray while it was feeding (a refill at a runout pause). Neighbours with
    the same tray and the same attribution merge.

    The spool in a tray at a layer is the last identity event on that tray at
    or before the layer: the start, a tray change to it, or a reel loaded into
    it — in journal order, so a later event on the same layer wins; a refill
    counts from its runout's layer (``_refill_layers``). A tray the
    journal holds no spool boundary for (no runout, no reel loaded) is left for
    the writer to resolve (``frozen=False``) — unless part of the print's feed is
    stated unknown: the binding now may then hold a change nobody recorded, so a
    known stretch takes its reel from the journal's identity events, and nothing
    when there are none (post-rebuild F4).

    A runout tail of a tray (post-rebuild F-R4) is read as ``journal_boundaries_for_tray``
    reads it: its assignments and its own runout are not boundaries, and the identity
    changes at the episode's ``feed_return`` (``tail_identity_changes``).
    """
    from backend.app.services.print_usage_journal import tail_episodes, without_stale_refill_runouts

    chronology = normalize_tray_changes(tray_changes)
    if not chronology_splits(chronology):
        return []
    all_events = sorted(without_stale_refill_runouts(list(journal_events or [])), key=lambda e: e.id)
    episodes = tail_episodes(all_events)
    owned = tail_owned_ids(all_events, episodes)
    events = [e for e in all_events if e.id not in owned]
    history_lost = any(tray == UNKNOWN_FEED for tray, _layer in chronology)

    intervals: list[FeedInterval] = []
    for idx, (tray, start) in enumerate(chronology):
        end = chronology[idx + 1][1] if idx + 1 < len(chronology) else None
        if tray == UNKNOWN_FEED:
            # Nobody observed this stretch: frozen as nobody's, never filled from a live slot.
            intervals.append(FeedInterval(start, tray, None, None, True))
            continue
        tray_episodes = [ep for ep in episodes if ep.origin == tray]
        if not _has_spool_boundary(events, tray) and not tray_episodes and not history_lost:
            intervals.append(FeedInterval(start, tray, None, None, False))
            continue
        refills = _refill_layers(events, tray)
        marks = [
            ((e.id, 0), refills.get(e.id, e.layer_num), e.spool_id, e.spoolman_spool_id)
            for e in _identity_events(events, tray)
        ]
        for ep in tray_episodes:
            marks.extend(
                (order, layer, spool, spoolman)
                for layer, spool, spoolman, order in tail_identity_changes(ep, all_events)
            )
        marks.sort(key=lambda mark: mark[0])  # journal order
        current: tuple[int | None, int | None] | None = None
        changes: list[tuple[int, int | None, int | None]] = []
        for _order, layer, spool, spoolman in marks:
            if layer <= start:
                current = (spool, spoolman)
            elif end is None or layer < end:
                changes.append((layer, spool, spoolman))
        changes.sort(key=lambda change: change[0])  # stable: journal order within a layer
        first = (start, *current) if current is not None else (start, None, None)
        stretch = [first]
        for change in changes:
            if stretch[-1][0] == change[0]:
                stretch[-1] = change  # a later identity on the same layer wins
            else:
                stretch.append(change)
        intervals.extend(FeedInterval(layer, tray, spool, spoolman, True) for layer, spool, spoolman in stretch)

    merged: list[FeedInterval] = []
    for iv in intervals:
        prev = merged[-1] if merged else None
        if (
            prev is not None
            and prev.tray == iv.tray
            and prev.frozen == iv.frozen
            and (prev.spool_id, prev.spoolman_spool_id) == (iv.spool_id, iv.spoolman_spool_id)
        ):
            continue
        merged.append(iv)
    return merged


def add_autoswitch_purge(
    intervals: list[FeedInterval], grams: list[float], journal_events: list | None, purge_grams: float
) -> tuple[list[FeedInterval], list[float]]:
    """The emergency-swap purge of each autoswitch, charged to the backup that took over.

    The slicer's estimate holds the planned colour-change flushes but not the
    purge of an AMS backup switch — the backup reel feeds it, so it lands on
    the backup's interval: the first interval of ANOTHER tray starting within
    one layer of the runout. Added once per runout.

    ⚠️ It does not vanish with a zero-length interval (spec): a backup that fed
    the purge and nothing a layer number sees normalizes away, so the purge
    becomes an interval of its own — the backup the journal names for the
    runout (the first tray change to another tray by the next layer, as
    ``usage_tracker.journal_boundaries_for_tray`` names it), at the runout
    layer, appended after the print's intervals; ``None`` spool when the
    journal names none, which the writers report as not recorded. Returns the
    intervals to charge and their grams. ``runout_purge_grams`` defaults to 0.
    """
    from backend.app.models.print_usage_event import EVENT_RUNOUT, EVENT_TRAY_CHANGE, KIND_AUTOSWITCH
    from backend.app.services.print_usage_journal import without_stale_refill_runouts

    charged = list(intervals)
    out = list(grams)
    if purge_grams <= 0 or not journal_events:
        return charged, out
    events = sorted(without_stale_refill_runouts(list(journal_events)), key=lambda e: e.id)
    for runout in events:
        if runout.event != EVENT_RUNOUT or runout.kind != KIND_AUTOSWITCH or runout.global_tray_id is None:
            continue
        idx = next(
            (
                i
                for i, iv in enumerate(intervals)
                if iv.tray != runout.global_tray_id and abs(iv.start_layer - runout.layer_num) <= 1
            ),
            None,
        )
        if idx is not None:
            out[idx] += purge_grams
            continue
        backup = next(
            (
                e
                for e in events
                if e.id > runout.id
                and e.event == EVENT_TRAY_CHANGE
                and e.global_tray_id is not None
                and e.global_tray_id != runout.global_tray_id
                and e.layer_num <= runout.layer_num + 1
            ),
            None,
        )
        if backup is not None:
            charged.append(
                FeedInterval(runout.layer_num, backup.global_tray_id, backup.spool_id, backup.spoolman_spool_id, True)
            )
        else:
            charged.append(FeedInterval(runout.layer_num, runout.global_tray_id, None, None, True))
        out.append(purge_grams)
    return charged, out


# ── Where a tray feeds, and what stood in the trays when the print started (G03 §H0, §H8) ──

#: The shape of ``start_tray_snapshot``, stored with it.
START_SNAPSHOT_VERSION = 1


def feed_path(
    tray: int | None,
    *,
    layout,
    rack=None,
    extruder_map: dict | None = None,
    dual_nozzle: bool = False,
    fts_installed: bool = False,
) -> int | None:
    """Where tray ``tray`` feeds: the one answer to "the same feed path" (G03 §H0).

    A backup, the tray before a tray and a runout's predecessor are looked for only among the trays of
    one path, because the printer switches between those alone:

    - a direct rack (H3C, P3C): the dock of the tray's hotend -- rack slot k is dock k, external input v
      dock ``255 - v``, a tray of a sub-AMS the hotend whose ``bind_ams`` names its unit
      (``direct_rack.hotend_of_tray``). Not the extruder: on a direct rack every tray is extruder 0;
    - a multi-nozzle printer (H2D, X2D...): the tray's extruder -- an AMS by the printer's extruder map,
      the external holders by their id (254 Ext-L feeds 1, 255 Ext-R 0). An AMS behind a Filament Track
      Switch has none: the switch leads a tray to either nozzle;
    - any other printer: one path, 0, the external holder's too. The extruder map is filled from every
      unit's ``info`` whatever the nozzle count, so it is read on a multi-nozzle printer only.

    None is unknown: no tray (``UNKNOWN_FEED``), a sub-AMS no hotend names, an AMS the map does not name
    or one behind the switch.
    """
    if tray is None or isinstance(tray, bool) or tray < 0:
        return None
    if layout.direct_rack:
        rack_slot = layout.rack_slot(tray)
        if rack_slot is not None:
            return rack_slot[1]
        if layout.is_external(tray):
            return EXTERNAL_MAIN_ID - tray
        hotend = hotend_of_tray(rack, layout, tray) if rack is not None else None
        return hotend.addr if hotend is not None else None
    if not dual_nozzle:
        return 0
    if layout.is_external(tray):
        return 1 if tray == EXTERNAL_DEPUTY_ID else 0
    if fts_installed or not extruder_map:
        return None
    return as_int(extruder_map.get(str(layout.slot_key(tray)[0])))


def _units_of(raw_data) -> list:
    units = raw_data.get("ams") if isinstance(raw_data, dict) else None
    if isinstance(units, dict):  # some pushes nest it as {"ams": {"ams": [...]}}
        units = units.get("ams")
    return units if isinstance(units, list) else []


def _snapshot_entry(tray: dict, present: bool | None, path: int | None) -> dict:
    entry = {
        "present": present,
        "type": str(tray.get("tray_type") or ""),
        "color": str(tray.get("tray_color") or ""),
        "idx": str(tray.get("tray_info_idx") or ""),
        "path": path,
    }
    cols = tray.get("cols")
    if isinstance(cols, list) and len(cols) > 1:
        entry["cols"] = [str(c) for c in cols]
    return entry


def start_tray_snapshot(
    raw_data,
    *,
    start_seen: bool,
    presence: dict[int, bool],
    layout,
    rack=None,
    extruder_map: dict | None = None,
    dual_nozzle: bool = False,
    fts_installed: bool = False,
) -> dict:
    """What stood in each tray when the print started (G03 §H8): the one home of "what was there at the start".

    For every tray the printer reports -- each AMS slot and each external input -- its presence, declared
    type, colour and preset (``tray_info_idx``) and its feed path (``feed_path``). ``presence`` is
    ``print_usage_journal.slot_presence_by_tray``: AMS slots only, and a slot it does not answer for is
    unknown (``None``), never empty. ``start_seen`` marks a session the start boundary made on a start it
    saw before any layer was printed (H0); only such a snapshot proves a layer-0 state.
    """
    paths = {
        "layout": layout,
        "rack": rack,
        "extruder_map": extruder_map,
        "dual_nozzle": dual_nozzle,
        "fts_installed": fts_installed,
    }
    trays: dict[str, dict] = {}
    for unit in _units_of(raw_data):
        if not isinstance(unit, dict):
            continue
        ams_id = as_int(unit.get("id"))
        if ams_id is None:
            continue
        for tray in unit.get("tray") or []:
            slot = as_int(tray.get("id")) if isinstance(tray, dict) else None
            if slot is None:
                continue
            gid = layout.global_tray_id(ams_id, slot)
            trays[str(gid)] = _snapshot_entry(tray, presence.get(gid), feed_path(gid, **paths))
    externals = raw_data.get("vt_tray") if isinstance(raw_data, dict) else None
    for tray in externals if isinstance(externals, list) else [externals]:
        gid = as_int(tray.get("id")) if isinstance(tray, dict) else None
        if gid is None or not layout.is_external(gid):
            continue
        # The external holder's own presence flag is never read (``slot_presence_by_tray``): unknown.
        trays[str(gid)] = _snapshot_entry(tray, None, feed_path(gid, **paths))
    return {"version": START_SNAPSHOT_VERSION, "start_seen": bool(start_seen), "trays": trays}


def snapshot_tray(snapshot: dict | None, tray: int | None) -> dict | None:
    """The start snapshot's entry for ``tray``; None when there is no snapshot or it does not know the tray."""
    if not isinstance(snapshot, dict) or tray is None:
        return None
    entry = (snapshot.get("trays") or {}).get(str(tray))
    return entry if isinstance(entry, dict) else None


def start_seen_of(snapshot: dict | None) -> bool:
    """Whether the snapshot was taken on a start seen before any layer (H0); no snapshot never is."""
    return isinstance(snapshot, dict) and snapshot.get("start_seen") is True


def path_at_start(snapshot: dict | None, tray: int | None) -> int | None:
    """Tray ``tray``'s feed path as the snapshot recorded it; unknown without a snapshot (H2 then refuses)."""
    entry = snapshot_tray(snapshot, tray)
    path = entry.get("path") if entry is not None else None
    return path if isinstance(path, int) and not isinstance(path, bool) else None


def empty_at_start(snapshot: dict | None, tray: int | None) -> bool:
    """True only when the slot's own presence bit said "no reel" at the start; anything else is unknown."""
    entry = snapshot_tray(snapshot, tray)
    return entry is not None and entry.get("present") is False


# ── The same filament (G03 §H0) ──────────────────────────────────────────────


@dataclass(frozen=True)
class FilamentFacts:
    """What is known of the filament a tray held: its preset id, its declared material and its
    colour stops (``RRGGBB``, alpha dropped). ``colors`` None is a colour nobody may compare —
    the slicer's own colour is never set against a reel's (r5 N-L3)."""

    idx: str | None
    material: str | None
    colors: tuple[str, ...] | None


def _rgb_stops(values) -> tuple[str, ...] | None:
    stops = []
    for value in values or ():
        text = str(value or "").strip().lstrip("#").upper()
        if len(text) < 6 or any(ch not in "0123456789ABCDEF" for ch in text[:6]):
            return None
        stops.append(text[:6])
    return tuple(stops) or None


def _facts(idx, material, colors) -> FilamentFacts | None:
    idx = str(idx or "").strip() or None
    material = str(material or "").strip() or None
    if idx is None and material is None:
        return None
    return FilamentFacts(idx, material, colors)


def filament_of_snapshot(entry: dict | None) -> FilamentFacts | None:
    """The filament a tray declared at the start (the H8 snapshot); None when it declared none."""
    if not isinstance(entry, dict) or not str(entry.get("type") or "").strip():
        return None
    cols = entry.get("cols")
    stops = _rgb_stops(cols if isinstance(cols, list) and len(cols) > 1 else [entry.get("color")])
    return _facts(entry.get("idx"), entry.get("type"), stops)


def filament_of_slicer(slot: dict | None) -> FilamentFacts | None:
    """The slicer's filament of a slot — its material only: a project's colour is often not the
    colour a third-party reel declares, so it is never compared (r5 N-L3)."""
    if not isinstance(slot, dict):
        return None
    return _facts(slot.get("tray_info_idx") or slot.get("filament_id"), slot.get("type"), None)


def filament_of_reel(*, idx, material, rgba=None, extra_colors=None) -> FilamentFacts | None:
    """A reel's own filament (an inventory spool, a Spoolman spool): ``extra_colors`` is the
    comma-separated stops of a multicolour reel, else ``rgba`` is its one colour."""
    stops = [part for part in str(extra_colors or "").split(",") if part.strip()]
    return _facts(idx, material, _rgb_stops(stops if len(stops) > 1 else [rgba]) if (stops or rgba) else None)


def _catalog_family(idx: str | None):
    if not idx:
        return None
    from backend.app.utils.filament_catalog import get_family

    return get_family(idx)


def _base_material(facts: FilamentFacts) -> str | None:
    """The base material, support-aware: Bambu's Support For PLA is PLA-S, never PLA."""
    from backend.app.utils.filament_types import canonical_filament_type, routing_filament_type

    family = _catalog_family(facts.idx)
    raw = (family.filament_type if family is not None and family.filament_type else facts.material) or ""
    return canonical_filament_type(routing_filament_type(raw.strip(), facts.idx).strip()) or None


def _is_generic(idx: str | None) -> bool | None:
    family = _catalog_family(idx)
    return None if family is None else (family.vendor or "").strip().lower() == "generic"


def _same_material(a: FilamentFacts, b: FilamentFacts) -> bool | None:
    if a.idx and b.idx and a.idx == b.idx:
        return True
    base_a, base_b = _base_material(a), _base_material(b)
    if base_a and base_b and base_a != base_b:
        return False  # another material, whatever the presets say
    if a.idx and b.idx:
        generic_a, generic_b = _is_generic(a.idx), _is_generic(b.idx)
        if generic_a or generic_b:
            return True if base_a and base_b else None  # a Generic profile: the base decides
        if generic_a is False and generic_b is False:
            return False  # two named presets, not the same
    return None


def same_filament(a: FilamentFacts | None, b: FilamentFacts | None) -> bool | None:
    """Do two trays hold the same filament (G03 §H0): True, False or None (unknown).

    The same preset id, or — a Generic profile on either side — the same base material
    (``filament_catalog`` family type); and the same colour stops when both colours are known
    (alpha aside; a multicolour reel compares its stops). A colour on one side only is no veto.
    """
    if a is None or b is None:
        return None
    material = _same_material(a, b)
    if material is False:
        return False
    if a.colors is not None and b.colors is not None and a.colors != b.colors:
        return False
    return material


def trays_hold_same_filament(
    a: int,
    b: int,
    *,
    snapshot: dict | None,
    slicer: dict[int, dict] | None = None,
    reels: dict[int, FilamentFacts | None] | None = None,
) -> bool | None:
    """``same_filament`` of trays ``a`` and ``b``, like with like (G03 §H0).

    Declared with declared when the start snapshot knows both. A mapped tray whose snapshot is
    silent (an empty reel reports nothing, #3840) is its slot's slicer filament, material only
    (``slicer``: the start mapping's tray → its ``filament_usage`` entry) — the firmware backs up
    only the same filament, so the material deciding is the firmware's own reason (r6 R5-I3).
    Otherwise the reels the journal froze for both (``reels``). Otherwise unknown. Never the
    live state: the booking may come late, and trays change meanwhile (F15).
    """
    declared_a = filament_of_snapshot(snapshot_tray(snapshot, a))
    declared_b = filament_of_snapshot(snapshot_tray(snapshot, b))
    if declared_a is not None and declared_b is not None:
        return same_filament(declared_a, declared_b)
    slicer = slicer or {}
    if declared_a is None and declared_b is not None and a in slicer:
        return same_filament(filament_of_slicer(slicer[a]), declared_b)
    if declared_b is None and declared_a is not None and b in slicer:
        return same_filament(declared_a, filament_of_slicer(slicer[b]))
    reels = reels or {}
    return same_filament(reels.get(a), reels.get(b))


# ── The observation gap and the reel empty at the start (G03 §H7, §H5) ───────


def first_observation_gap(journal_events: list | None):
    """The print's first observation gap (``EVENT_OBSERVATION_GAP``), or None."""
    from backend.app.models.print_usage_event import EVENT_OBSERVATION_GAP

    gaps = [e for e in journal_events or [] if e.event == EVENT_OBSERVATION_GAP]
    return min(gaps, key=lambda e: e.id) if gaps else None


def after_observation_gap(entry: tuple[int, int], journal_events: list | None) -> bool:
    """Whether a chronology entry ``(tray, layer)`` may have been seen after the first gap (G03 §H7).

    The memory's entries carry no journal id, so the order is conservative: an entry on a layer
    at or past the gap's is after it, unless the journal holds that very feed before the gap.
    """
    from backend.app.models.print_usage_event import EVENT_START, EVENT_TRAY_CHANGE

    gap = first_observation_gap(journal_events)
    if gap is None:
        return False
    tray, layer = entry
    if layer < gap.layer_num:
        return False
    return not any(
        e.event in (EVENT_START, EVENT_TRAY_CHANGE)
        and e.global_tray_id == tray
        and e.layer_num == layer
        and e.id < gap.id
        for e in journal_events or []
    )


def emptied_start_backup(
    raw_chronology: list[tuple[int, int]] | None,
    *,
    fed_slot: dict,
    slot_to_tray: list | None,
    start_mapping: bool,
    snapshot: dict | None,
    journal_events: list | None,
    journal_answered: bool,
) -> int | None:
    """The backup that fed a single-filament print from its start, the mapped reel empty (#3840, G03 §H5).

    A chronology of one entry ``(B, L)`` of an unmapped AMS tray: the mapped reel was empty and the
    firmware loaded its backup before the first report. ``[(A, 0), (B, L)]`` would hand the empty
    reel the layers 0..L, so the print is B's from 0 (N7), charged as a ``sole_feeding_tray`` is.
    Only on proof, else None and the ladder stands:

    * the start mapping (``start_mapping``; never the live one, never a print from the screen);
    * a start seen (H0) and the entry before every observation gap (H7) — a seed and an adoption
      make up a "start" of their own;
    * L > 0, or L = 0 with the mapped tray's own presence bit empty at the start (F6: our boundary
      always seeds ``(tray_now, 0)``, and without proof that is the last print's remnant);
    * the same filament, as the start declared it (``trays_hold_same_filament``: the firmware backs
      up nothing else; the emptied tray is its slot's slicer material, its colour never compared);
    * neither tray an external input, the backup no other slot's mapped tray, both on one feed
      path when both are known;
    * the journal has not already answered for the mapped tray (``journal_answered``: its runout
      rescue, ``usage_tracker.journal_boundaries_for_tray``).

    Both writers call it with what they hold — the mapping stored at the start, the fed slot.
    """
    if not start_mapping or journal_answered:
        return None
    index = int(fed_slot.get("slot_id") or 0) - 1
    trays = list(slot_to_tray or [])
    mapped = trays[index] if 0 <= index < len(trays) else None
    if not isinstance(mapped, int) or isinstance(mapped, bool) or mapped < 0:
        return None
    others = {t for i, t in enumerate(trays) if i != index and isinstance(t, int) and t >= 0}
    entries = [tuple(entry) for entry in raw_chronology or []]
    if len(entries) != 1:
        return None
    tray, layer = entries[0]
    if not isinstance(tray, int) or tray < 0 or tray in (mapped, UNKNOWN_FEED):
        return None
    if is_external_id(tray) or is_external_id(mapped) or tray in others:
        return None
    if not start_seen_of(snapshot) or after_observation_gap((tray, layer), journal_events):
        return None
    if layer <= 0 and not empty_at_start(snapshot, mapped):
        return None
    path_a, path_b = path_at_start(snapshot, mapped), path_at_start(snapshot, tray)
    if path_a is not None and path_b is not None and path_a != path_b:
        return None
    if trays_hold_same_filament(mapped, tray, snapshot=snapshot, slicer={mapped: fed_slot}) is not True:
        return None
    return tray
