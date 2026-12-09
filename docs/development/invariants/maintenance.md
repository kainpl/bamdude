# Invariants: Maintenance

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

## A maintenance task is reset in one place

A task is reset through `services/maintenance_reset.record_reset(db, item, *, performer, notes, hours)`: it writes the `MaintenanceHistory` row with the names as they are now (the printer's, the task's, the user's or the chat's — N09: they outlive all of them) and moves the task's `last_performed_at` / `last_performed_hours`. It flushes and never commits; the caller owns the transaction and, after its commit, sends `announce_reset` (the MQTT relay's maintenance-reset event, which never fails the reset). `Performer` names who the write is recorded against: `Performer.of_user` (an API key's reset is its owner's, through `acting_user`), `Performer.of_chat` (a chat bound to a user carries the user's name, else its label), `NOBODY`.

Every door goes through it: `POST /maintenance/items/{id}/perform` (which the Printers page's bulk dialog also calls), the Telegram bot's «done» button, and a downtime record of the extended maintenance when it ticks the tasks it did.

Why: the route and the bot built the history row and moved the counter each in its own code, and the two copies had already drifted — the bot stamped `performed_at`, the route left it to the server default. A third door (the downtime record) would have been a third copy. Guard: `test_maintenance_reset_has_one_writer.py` — an AST walk of `backend/app` (migrations aside) finds `MaintenanceHistory(...)` built and `last_performed_hours` / `last_performed_at` assigned only in the writer. Vault: `40-invariants/inv-maintenance-reset-one-writer.md`.

## A downtime record has one writer, and a printer has at most one open

«Extended maintenance» (`extended_maintenance_enabled`, off by default) keeps a journal of the stretches a printer could not print. Its one writer is `services/downtime_records.py`; the doors only call it and every writer flushes, the caller commits.

- **The triggers** — an HMS error the notification path would announce (minus the farm's «not downtime» list, `services/downtime_hms`), a failed print, an AI detection's pause, entering the maintenance mode, the printer going offline — call `open_or_attach(db, printer_id, Trigger(...))`. The first opens a record (`opened_by="system"`, `started_at = auto_started_at`, the printer's hours and name); the next attach to it as events. The printer running again calls `close_open`.
- **One open record per printer** is the partial unique index `ix_downtime_records_one_open` (`printer_id` where `ended_at IS NULL AND printer_id IS NOT NULL`). The INSERT runs in a savepoint; a racing second open is refused by the index and attaches to the record the other writer opened. A person's open beside an open record is `RecordAlreadyOpen` (with its id); a backdated, closed record beside it is fine.
- **A person's doors**: `open_manual` (open, or closed at creation), `edit` (what was sent; an open record's end is set only by closing it; an end before the start is refused), `close_by_person`, `mark_not_downtime` (kept, counted nowhere; optionally its first HMS code joins the list, once), `assign_cause` (several at once), `complete_tasks` (the record's printer's tasks only, through `maintenance_reset.record_reset` with `downtime_record_id`; the hours are the record's end), `delete_record` (its events, parts used and photo rows go; the task history stays, detached).
- **Switched off**, the triggers write nothing; what was written stays and shows again when the module is switched back on.
- **A deleted printer** (`forget_printer`): its open record closes at the deletion and every record stays under the printer's name, detached — whatever the switch.
- **A record never takes a printer out of the queue.** Only the maintenance mode does that; a downtime is an account of what happened, not a gate.

Why: the triggers fire from five places in the status and completion paths, and a person writes from the web and the bot. Spread over those, two writers would race to open a second record for one printer, and a switched-off farm would still collect rows. One module and one index make both impossible. Guard: `test_downtime_records_have_one_writer.py` — an AST walk of `backend/app` (migrations aside) finds `DowntimeRecord(...)` / `DowntimeEvent(...)` built and `update(DowntimeRecord)` only in the writer, and, in a module that names the record at all, no write of its `started_at`, `ended_at`, `cause_id` or `not_downtime`. Vault: `40-invariants/inv-downtime-record-one-writer.md`.

## A spare part is its group, manufacturer and normalised values, decided in one function

The spare-parts catalog of «Extended maintenance» has one writer, `services/spare_parts_catalog.py`. A group names its characteristics (some numeric); an item is the group, its manufacturer and its values, and that is its identity: `identity_key(manufacturer, values, numeric_ids)`, stored on the item and unique within the group (`uq_spare_part_items_group_identity`).

- **One spelling of a part finds the item another spelling made.** `normalise_value` trims, collapses inner spaces and folds case Unicode-aware (`casefold`: «ОРИГІНАЛ» is «оригінал»); on a numeric characteristic the decimal comma is a point and a value that reads as a number is the number (`0,4 `, `0.4` and `0.40` are one; `1,0` is `1`). A text characteristic keeps its comma. `find_or_create_item` returns the existing item unchanged (`created` false) or makes one.
- **The identity is ordered by the characteristic's id**, each non-empty value tagged with it — reordering the characteristics on the page never moves an identity, and a missing value is an empty one.
- **A change that would make two items one is refused** (409 `item_identity_taken`, naming the other item): an item's values edited onto another's, a characteristic made numeric so that two spellings meet. The group's identities are recomputed in the same flush, through a placeholder so the unique index never sees a transient clash. A characteristic with values is not removed (409 `characteristic_in_use`).
- **Compatible printer models are a property of the item, not its identity**; none means it fits any printer. For a printer the compatible and universal items come first.
- **A group or an item in use is archived, never deleted.** The values a person typed are kept as typed (tidied); the item's shown name is made of its group, manufacturer and values.

Why: the catalog fills from free text typed at a repair and, in the next stage, at a stock receipt. Without one rule, «0,4» and «0.4» or a different case would become separate items, each with its own stock and history — the miscount the catalog exists to prevent. Guard: `test_spare_part_identity.py` — the normalisation cases and an AST walk of `backend/app` that finds `SparePartItem(...)` built and `identity_key` assigned only in the catalog service. Vault: `40-invariants/inv-spare-part-identity-one-function.md`.
