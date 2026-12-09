# Invariants: Maintenance

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

## A maintenance task is reset in one place

A task is reset through `services/maintenance_reset.record_reset(db, item, *, performer, notes, hours)`: it writes the `MaintenanceHistory` row with the names as they are now (the printer's, the task's, the user's or the chat's — N09: they outlive all of them) and moves the task's `last_performed_at` / `last_performed_hours`. It flushes and never commits; the caller owns the transaction and, after its commit, sends `announce_reset` (the MQTT relay's maintenance-reset event, which never fails the reset). `Performer` names who the write is recorded against: `Performer.of_user` (an API key's reset is its owner's, through `acting_user`), `Performer.of_chat` (a chat bound to a user carries the user's name, else its label), `NOBODY`.

Every door goes through it: `POST /maintenance/items/{id}/perform` (which the Printers page's bulk dialog also calls), the Telegram bot's «done» button, and a downtime record of the extended maintenance when it ticks the tasks it did.

Why: the route and the bot built the history row and moved the counter each in its own code, and the two copies had already drifted — the bot stamped `performed_at`, the route left it to the server default. A third door (the downtime record) would have been a third copy. Guard: `test_maintenance_reset_has_one_writer.py` — an AST walk of `backend/app` (migrations aside) finds `MaintenanceHistory(...)` built and `last_performed_hours` / `last_performed_at` assigned only in the writer. Vault: `40-invariants/inv-maintenance-reset-one-writer.md`.
