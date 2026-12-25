"""The queue's «To do» list: what each waiting job needs a person for (upstream #3615, G02 N15).

Two sources, neither parsed from ``waiting_reason`` text: the printers' live state (a print paused for
filament, a plate to clear, an empty plate changer, no usable SD card, a sensor interlock, a failed power-on)
and the jobs' own state (staged for a manual start, plus the structured filament holds the two schedulers
record beside the words they write). The jobs come from both queues: a printer queue's rows belong to their
printer, an AutoQueue job to «Any <model>» until it is placed. This module holds the shared records and the
pure part of the list; the route gathers the inputs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from backend.app.services import filament_first
from backend.app.utils.printer_storage import REASON_CARD_UNUSABLE, REASON_NO_CARD_NO_INTERNAL

KIND_FILAMENT_RUNOUT = "filament_runout"
KIND_PLATE_CLEAR = "plate_clear"
KIND_PLATE_CHANGER_EMPTY = "plate_changer_empty"
# No usable SD card (upstream #3993): the hold's own code (``print_storage_hold``) is the entry's kind.
KIND_NO_SD_CARD = REASON_NO_CARD_NO_INTERNAL
KIND_SD_CARD_UNUSABLE = REASON_CARD_UNUSABLE
KIND_SENSOR_INTERLOCK = "sensor_interlock"
KIND_POWER_ON_FAILED = "power_on_failed"
KIND_LOAD_FILAMENT = "load_filament"
KIND_START_STAGED = "start_staged"

# Order of the entries inside one group: a print stopped halfway, then what keeps the printer from taking any
# job, then the filament, then the jobs that only wait for a start.
_KIND_ORDER = (
    KIND_FILAMENT_RUNOUT,
    KIND_PLATE_CLEAR,
    KIND_PLATE_CHANGER_EMPTY,
    KIND_NO_SD_CARD,
    KIND_SD_CARD_UNUSABLE,
    KIND_SENSOR_INTERLOCK,
    KIND_POWER_ON_FAILED,
    KIND_LOAD_FILAMENT,
    KIND_START_STAGED,
)

#: The two queues a job lives in: a printer's own queue, or the AutoQueue.
PRINTER_QUEUE = "printer"
AUTO_QUEUE = "auto"

#: The routing refusals the list names a filament for, in both queues: a spool a person can load or swap
#: (``filament_first.WAIT_REASONS``), a switched-off printer whose last known trays lack it, and an AMS 3P slot
#: whose filament a hand has to put into its PrintTool.
LOAD_REASONS = filament_first.WAIT_REASONS | {"printer_off_missing_filament", "rack_slot_not_loaded"}


@dataclass(frozen=True)
class ShortTray:
    """A tray whose spool has too little filament for the job (upstream #3137).

    ``slot`` is the tray as the printer card names it, labelled by the server's one tray-number home;
    ``remaining_grams`` is None when the amount is not known.
    """

    slot: str
    remaining_grams: float | None = None


@dataclass(frozen=True)
class TodoFilament:
    """One filament a job waits for. ``color`` is "#RRGGBB" or empty.

    ``no_stock`` marks a filament no spool in the inventory has left (G02 N16).

    ``short`` marks a filament that is loaded but in too little amount: a spool holds less than the job
    needs. ``short_trays`` name the tray of that spool and ``required_grams`` is what the job prints of the
    filament.

    ``slots`` names the AMS 3P slot the filament lies in, for a job that waits until a hand feeds it from there.

    None of these takes part in equality, so a list of filaments compares as it did before they existed.
    """

    type: str
    color: str
    color_name: str = ""
    no_stock: bool = False
    short: bool = field(default=False, compare=False)
    short_trays: tuple[ShortTray, ...] = field(default=(), compare=False)
    required_grams: float | None = field(default=None, compare=False)
    slots: str = field(default="", compare=False)


@dataclass(frozen=True)
class FilamentHold:
    """Why one job is held on filament, for one printer.

    ``printer_id`` None is a hold that names no printer (an AutoQueue job's farm-wide refusal).
    """

    printer_id: int | None
    filaments: tuple[TodoFilament, ...]


@dataclass(frozen=True)
class PausedForFilament:
    """A print that stands paused for filament. ``job`` is its queue row -- None for a print BamDude did not
    send, or one the caller may not see. ``detail`` is the printer's own message, ``filaments`` the reel that
    ran out, where the usage journal knows it."""

    job: TodoJob | None = None
    detail: str | None = None
    filaments: tuple[TodoFilament, ...] = ()


def normalize_hex(value: object) -> str:
    """ "#RRGGBB" from "RRGGBB", "#rrggbbaa" and the like; empty when it is no colour."""
    if not isinstance(value, str):
        return ""
    raw = value.strip().lstrip("#")[:6]
    if len(raw) != 6 or any(c not in "0123456789abcdefABCDEF" for c in raw):
        return ""
    return f"#{raw.upper()}"


def filament_from_facts(facts: Mapping, raw: Mapping | None = None) -> TodoFilament | None:
    """The filament a refusal's facts name (``filament_routing._refusal_params``).

    ``facts`` are the facts as the sentence names them: ``wanted`` is what it asks for, ``colour`` the saved or
    catalogue name, or the hex when neither has one, ``none_left`` the inventory's «none left». ``raw`` are the
    same facts before the catalogue named the colour (``ColourNames.named`` takes the hex away): the swatch's
    colour comes from them. None when the facts name no filament.
    """
    wanted = str(facts.get("wanted") or "").strip()
    if not wanted:
        return None
    colour = str(facts.get("colour") or "").strip()
    raw = raw or {}
    hex_colour = (
        normalize_hex(facts.get("colour_hex"))
        or normalize_hex(colour)
        or normalize_hex(raw.get("colour_hex"))
        or normalize_hex(raw.get("colour"))
    )
    name = "" if not colour or normalize_hex(colour) else colour
    return TodoFilament(
        type=wanted,
        color=hex_colour,
        color_name=name,
        no_stock=bool(facts.get("none_left")),
        slots=str(facts.get("rack_slots") or ""),
    )


@dataclass
class TodoJob:
    """A pending job as the list needs it."""

    queue: str
    id: int
    name: str
    # Printers the job could go to: its own printer, or every printer an AutoQueue job could be placed on
    # that the caller may see.
    printer_ids: frozenset[int]
    # A printer queue's printer; None for an AutoQueue job.
    pinned_id: int | None
    # An AutoQueue job's model and location, which name its «Any <model>» group.
    model_key: str | None
    model_label: str | None
    location_id: int | None
    location_label: str | None
    manual_start: bool
    # Whether the caller may start it now (only read for staged jobs).
    can_start: bool = False

    @property
    def key(self) -> tuple[str, int]:
        # Two tables, two id sequences: a job is its queue and its id.
        return (self.queue, self.id)


@dataclass
class _Group:
    printer_id: int | None
    printer_name: str
    target_model: str | None
    target_location: str | None
    first_index: int
    entries: dict[tuple, dict] = field(default_factory=dict)


def _sorted(filaments: Iterable[TodoFilament]) -> tuple[TodoFilament, ...]:
    return tuple(sorted(filaments, key=lambda f: (f.type, f.color, f.color_name)))


def _fil_key(filaments: Iterable[TodoFilament], trays: bool = True) -> tuple:
    # A short spool and a missing one of the same filament are two things to do, and so are a filament to
    # load and one to buy (G02 N16). Short spools in different trays are too, except where the trays are
    # dropped anyway (an AutoQueue job's printers, which ``_without_trays`` lists without a slot).
    return tuple(
        (
            f.type,
            f.color,
            f.short,
            f.no_stock,
            (*(t.slot for t in f.short_trays), f.slots) if trays else (),
        )
        for f in _sorted(filaments)
    )


def _most_needed(base: tuple[TodoFilament, ...], more: tuple[TodoFilament, ...]) -> tuple[TodoFilament, ...]:
    """``base`` with the larger ``required_grams`` of ``more`` (the same filaments, in the same order)."""
    if len(base) != len(more):
        return base
    merged = []
    for a, b in zip(base, more, strict=True):
        if a.short and b.short and b.required_grams is not None and (a.required_grams or 0) < b.required_grams:
            a = replace(a, required_grams=b.required_grams)
        merged.append(a)
    return tuple(merged)


def _without_trays(filaments: Iterable[TodoFilament]) -> tuple[TodoFilament, ...]:
    """The filaments without their tray (a short spool's, an AMS 3P slot), which belongs to one printer."""
    return tuple(replace(f, short_trays=(), slots="") if f.short_trays or f.slots else f for f in filaments)


def build_todo(
    jobs: list[TodoJob],
    printers: Mapping[int, str],
    holds: Mapping[tuple[str, int], list[FilamentHold]],
    plate_clear_ids: Iterable[int],
    interlock: Mapping[int, str],
    power_failed_ids: Iterable[int],
    plate_changer_empty: Mapping[int, int | None] | None = None,
    paused_for_filament: Mapping[int, PausedForFilament] | None = None,
    storage_holds: Mapping[int, str] | None = None,
) -> dict:
    """The response of ``GET /queue/todo``.

    ``jobs`` are the visible pending jobs in queue order (the printer queues' rows, then the AutoQueue's);
    ``printers`` maps the visible printer ids to their names; ``holds`` maps a job's key to its filament
    holds. Printer entries need a waiting job that could go to that printer. ``plate_changer_empty`` maps the
    printers whose plate changer has no plate left to their capacity (G02 N14), ``storage_holds``
    those without a usable SD card to the hold's code (upstream #3993). ``paused_for_filament`` are the
    printers whose print stands paused for filament: listed with that print, or with the jobs behind it when
    there is no row to name, and -- unlike the other printer entries -- with nothing waiting too: the print
    itself does. Their groups come first.
    """
    groups: dict[tuple, _Group] = {}
    index_of = {job.key: i for i, job in enumerate(jobs)}

    def group_for(printer_id: int | None, job: TodoJob | None, index: int) -> _Group:
        if printer_id is not None:
            key: tuple = ("p", printer_id)
        else:
            assert job is not None
            key = ("m", job.model_key, job.location_id)
        group = groups.get(key)
        if group is None:
            if printer_id is not None:
                group = _Group(printer_id, printers.get(printer_id, ""), None, None, index)
            else:
                assert job is not None
                label = job.model_label or ""
                group = _Group(None, label, label, job.location_label, index)
            groups[key] = group
        else:
            group.first_index = min(group.first_index, index)
        return group

    def add(group: _Group, kind: str, subkey: tuple, job: TodoJob, **extra) -> None:
        entry = group.entries.get((kind, subkey))
        if entry is None:
            entry = group.entries[(kind, subkey)] = {
                "kind": kind,
                "jobs": [],
                "detail": None,
                "printers": [],
                "plate_capacity": None,
                **extra,
            }
        elif "_filaments" in extra:
            # Another job waits for the same spool: the entry names the most any of them needs.
            entry["_filaments"] = _most_needed(entry["_filaments"], extra["_filaments"])
        if all((j["queue"], j["id"]) != job.key for j in entry["jobs"]):
            entry["jobs"].append(
                {
                    "queue": job.queue,
                    "id": job.id,
                    "name": job.name,
                    "can_start": kind == KIND_START_STAGED and job.can_start,
                }
            )

    for pid, paused in (paused_for_filament or {}).items():
        if pid not in printers:
            continue
        entry = {
            "kind": KIND_FILAMENT_RUNOUT,
            "jobs": [],
            "detail": paused.detail,
            "printers": [],
            "plate_capacity": None,
            "_filaments": paused.filaments,
        }
        group = group_for(pid, None, -1)
        group.entries[(KIND_FILAMENT_RUNOUT, ())] = entry
        for job in [paused.job] if paused.job else [job for job in jobs if pid in job.printer_ids]:
            add(group, KIND_FILAMENT_RUNOUT, (), job)

    # Printer-state entries, one per printer, listing the jobs that could go there.
    printer_kinds: list[tuple[str, int, str | None]] = []
    printer_kinds += [(KIND_PLATE_CLEAR, pid, None) for pid in plate_clear_ids]
    printer_kinds += [(KIND_PLATE_CHANGER_EMPTY, pid, None) for pid in (plate_changer_empty or {})]
    printer_kinds += [(code, pid, None) for pid, code in (storage_holds or {}).items()]
    printer_kinds += [(KIND_SENSOR_INTERLOCK, pid, reason) for pid, reason in interlock.items()]
    printer_kinds += [(KIND_POWER_ON_FAILED, pid, None) for pid in power_failed_ids]
    for kind, pid, detail in printer_kinds:
        if pid not in printers:
            continue
        waiting = [job for job in jobs if pid in job.printer_ids]
        if not waiting:
            continue
        group = group_for(pid, None, index_of[waiting[0].key])
        for job in waiting:
            add(group, kind, (), job)
        group.entries[(kind, ())]["detail"] = detail or None
        if kind == KIND_PLATE_CHANGER_EMPTY:
            group.entries[(kind, ())]["plate_capacity"] = (plate_changer_empty or {}).get(pid)

    for job in jobs:
        index = index_of[job.key]
        holds_of_job = holds.get(job.key, [])
        if job.pinned_id is not None:
            if job.pinned_id not in printers:
                continue
            group = group_for(job.pinned_id, None, index)
            for hold in holds_of_job:
                add(group, KIND_LOAD_FILAMENT, _fil_key(hold.filaments), job, _filaments=_sorted(hold.filaments))
        else:
            # An AutoQueue job's per-printer holds become one entry: the printers that miss the fewest
            # filaments are where loading them lets it start.
            visible = [h for h in holds_of_job if h.printer_id in printers and h.filaments]
            if visible:
                fewest = min(len(h.filaments) for h in visible)
                by_set: dict[tuple, tuple[tuple[TodoFilament, ...], set[int]]] = {}
                for hold in visible:
                    if len(hold.filaments) == fewest:
                        sets = by_set.setdefault(
                            _fil_key(hold.filaments, trays=False), (_sorted(hold.filaments), set())
                        )
                        assert hold.printer_id is not None
                        sets[1].add(hold.printer_id)
                for fils, ids in by_set.values():
                    # The tray of a short spool is named for one printer only.
                    fils = fils if len(ids) == 1 else _without_trays(fils)
                    add(
                        group_for(None, job, index),
                        KIND_LOAD_FILAMENT,
                        (_fil_key(fils), tuple(sorted(ids))),
                        job,
                        _filaments=fils,
                        printers=[{"id": pid, "name": printers[pid]} for pid in sorted(ids)],
                    )
            else:
                for hold in holds_of_job:
                    if hold.printer_id is None and hold.filaments:
                        add(
                            group_for(None, job, index),
                            KIND_LOAD_FILAMENT,
                            (_fil_key(hold.filaments), ()),
                            job,
                            _filaments=_sorted(hold.filaments),
                        )
        if job.manual_start:
            add(group_for(job.pinned_id, job, index), KIND_START_STAGED, (), job)

    out_groups = []
    count = 0
    for group in sorted(groups.values(), key=lambda g: g.first_index):
        entries = []
        for kind in _KIND_ORDER:
            for (k, _sub), entry in group.entries.items():
                if k != kind:
                    continue
                fils = entry.pop("_filaments", ())
                entry["filaments"] = [
                    {
                        "type": f.type,
                        "color": f.color,
                        "color_name": f.color_name,
                        "no_stock": f.no_stock,
                        "short": f.short,
                        "short_trays": [{"slot": t.slot, "remaining_grams": t.remaining_grams} for t in f.short_trays],
                        "required_grams": f.required_grams,
                        "slots": f.slots,
                    }
                    for f in fils
                ]
                entries.append(entry)
        if not entries:
            continue
        count += len(entries)
        out_groups.append(
            {
                "printer_id": group.printer_id,
                "printer_name": group.printer_name,
                "target_model": group.target_model,
                "target_location": group.target_location,
                "entries": entries,
            }
        )
    return {"count": count, "groups": out_groups}
